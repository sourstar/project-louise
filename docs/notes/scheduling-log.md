# The scheduling measurement log

**Append-only. One row per deployed scheduling change, written BEFORE the
next one starts.** `scheduling.md` says how the scheduler works and why;
this file says what each change actually did on the node, under what
conditions, so the next person can tell a win from a coincidence.

It exists because of 2026-09-23. Four fixes had moved throughput
19.9 → 64 docs/s over one night, recorded as four numbers in a commit
message with no statement of what the node was doing at the time. The next
change was then measured as "54.2 docs/s before, 24.3 after" — a 2.2x
regression — and *nothing in the record could rule out "different
articles"*, because wikipedia's documents differ by two orders of
magnitude and the two windows covered different parts of the corpus. The
regression happened to be real, and was only confirmed because the
per-document unit cost moved too. That was luck.

Then it happened again with the sign reversed: the next row, the same
change's good half on its own, read as "+3.5 % throughput for 4.1x the
CPU" — a second regression — until `chunks/doc` turned out to have gone
from 0.65 to 3.59. It was a 5.7x win. **A wikipedia document is not a unit
of work**, and a throughput number without its scenario is not evidence in
either direction.

## The rules

1. **No scheduling change is deployed without a row here** — filled in
   before the deploy (the `before` half) and completed after it.
2. **Record the scenario, not just the number.** Which collections had
   work and of what kind, the node mode, where in the corpus, what else was
   running. Two rows are comparable only if their scenarios are.
3. **Normalise by CHUNKS, not documents.** This is the one that matters and
   it was learned the hard way, twice in one night, in both directions. A
   wikipedia document is not a unit of work: a redirect-dense stretch of the
   corpus yields **~0.6 chunks per document**, a stretch of real articles
   **~3.6** — so `docs/s` between two windows can compare workloads that
   differ five-fold. Always record `chunks/doc`; it is what says whether two
   rows are comparable at all. Compare `chunks/s`, and `CPU per chunk` for
   efficiency. `ms/doc` inherits the same flaw and is only usable between
   rows with the same `chunks/doc`.
4. **A throughput number that moves without CPU moving, or CPU that moves
   without throughput, is a question, not a result.** Both times that
   happened here the answer was in `chunks/doc`.
5. **One change per deploy.** 2026-09-23 shipped two and the loss buried
   the win; the good half had to be re-measured on its own.
6. **Record reverts as rows.** A change that was backed out is the most
   valuable row in the file.

## How a row is measured

Same commands every time, so the numbers mean the same thing
(`scheduling.md` §7 for the reasoning):

```bash
# worker-tree CPU over 60 s, as a share of 1200 % (12 cores)
#   — the whole process tree, so the pool's children are counted
# throughput and the share of wall time actually inside batches
bash tools/sched_measure.sh <window-minutes>   # run ON THE NODE

# per-document unit cost, per stage — the scenario-independent one
docker logs --since <N>m ix-louise-rag-worker-1 | grep 'unit costs'

# how many pool children had work (since 601b3c0)
docker logs --since <N>m ix-louise-rag-worker-1 | grep 'parse pool'

# which thread is blocked on what — `dump`, NOT `record`:
#   record drops threads parked in wait() unless --idle
docker run --rm --pid=host --cap-add SYS_PTRACE pyspy:local py-spy dump --pid <pid>
```

---

## Rows

### 2026-08-26 — the reference snapshot

Not a change: the baseline costs in `scheduling.md` §4. Kept as the origin
of the series.

---

### 2026-09-23 (night) — four fixes, measured cumulatively

Commits `5b98358` (pool window kept full), `a671818` (affine sizer),
`f45994f` (lazy page bytes), `7d7512b` (damped step). Recorded in `9710e24`.

**Scenario — NOT RECORDED AT THE TIME.** Reconstructed from the commit and
the logs: wikipedia rdf/fts on its pipeline thread, gutenberg embedding,
pubmed caught up. Corpus position, node mode and concurrent GPU load were
not written down, and the four steps are cumulative rather than isolated —
so no single line below is attributable to its own change with confidence.

| step | docs/s |
|---|---|
| before | 19.9 (batches of 285, 75 s units) |
| + pool window kept full | 29.2 |
| + affine sizer, lazy page bytes | 72.5 (over 25 min, 66,000 documents) |
| + damped step (final) | 64.3 (longest unit 57 s → 32 s) |

Worker CPU: flat ~190 % of 1200 % → bursts of 1007 %, samples 108, 1007,
116, 238, 107, 109, 350, 209. Noted at the time: the parse phase uses ten
cores and the commit phase one, alternately.

**Verdict:** kept. **Caveat:** cumulative, scenario unrecorded — treat the
individual deltas as indicative only.

---

### 2026-09-23 02:xx — baseline before the admission change

No code change; the measurement the next row is compared against.

**Scenario.** Node running everything. wikipedia: the only collection with
parse work (rdf + fts on its one pipeline thread). gutenberg: embedding
only, its pipeline thread logging "rdf/fts caught up"; its chunking is
in-process (`worker_embed._load_chunks`) and never enters the pool. pubmed:
caught up, idle. The model pool serving bge-m3 and qwen3-embedding-4b; a 7 GiB
stranger had been on the card earlier in the day. `PARSE_PROCESSES=11`.

| metric | value |
|---|---|
| worker tree CPU | 77 % of 1200 % (60 s) |
| throughput | 54.2 docs/s (83 batches, 51,215 docs, 945 s in batches, 30 min window) |
| wall time inside batches | 945 s of 1800 s (53 %) |
| wikipedia rdf | 6.3 ms/doc |
| wikipedia fts | 10.2 ms/doc |
| **chunks/doc** | **~0.65** (fts lines: 1215/2025, 669/1024, 437/888, 1882/2700, 736/1000) |
| **chunks/s** | **~35** |
| **CPU per chunk** | **~22 ms** |
| pool children busy | 1 running, 10 in `futex_do_wait`; 132 % of 1200 % between them |
| parent thread | 5 % of one core |

**Corpus position: a redirect-dense stretch.** 0.65 chunks per document
means most of these documents produced no text at all — wikipedia's
redirects are kept as records. This is the number that makes the rows below
comparable, and it was very nearly not recorded.

`py-spy dump`: `pipeline-wikipedia` parked in `future.result()` inside
`parallel.compute`. The node was blocked end to end on pool admission
(`11 // 3 = 3` children, 6-task window, 22 slots available).

---

### 2026-09-23 00:53 — `601b3c0`, TWO changes at once — REGRESSION, reverted in part

Shipped together: (a) admission counts what is HELD, not who has been seen;
(b) parts cut at 8 per child instead of 2.

**Scenario.** As the baseline row, EXCEPT: the containers were recreated, so
the sizer restarted from its configured defaults (it is in-process and not
persisted) and the startup discovery scan ran. Measurement window 12 min
starting ~9 min after the restart, against a 30 min window before — **the
windows are not equal and cover different parts of the corpus.** This is
the comparability problem this file exists to stop.

| metric | before | after | |
|---|---|---|---|
| worker tree CPU | 77 % | **193 %** | ↑ |
| throughput | 54.2 docs/s | **24.3** | ↓ 2.2x |
| wall inside batches | 53 % | 40 % | ↓ |
| wikipedia rdf | 6.3 ms/doc | **28.8** | ↑ 4.6x |
| wikipedia fts | 10.2 ms/doc | **27.2** | ↑ 2.7x |
| **chunks/doc** | ~0.65 | **0.13 – 0.69** | comparable, if anything LIGHTER |
| manifest deferrals | — | 0 | |
| errors | — | none | |

**Verdict: (b) REVERTED, (a) not attributable from this row.** More CPU for
less work is redundant computation. The `chunks/doc` row is what makes this
a finding rather than a window artefact: the documents in the "after"
window were no heavier than the baseline's — several batches were markedly
lighter (1000 documents for 129 chunks) — and the per-document cost still
rose 4.6x. Which redundancy was not isolated; the likeliest is locality
(parts are cut by equal COUNT while wikipedia's documents come out of
shared multistream blocks, so every child holding one of a block's
documents decompresses the whole block).

*(`chunks/doc` added to this row retrospectively, from the captured log
lines, once the next row showed why it was the number that mattered.)*

**What this row cost, and the process lesson:** two changes in one deploy,
the loss hid the win, and (a) — which the `py-spy dump` above shows was a
real end-to-end block — has to be re-measured alone. Rule 5 above comes
from here.

---

### 2026-09-23 01:24 — `8b1aced`, admission alone (`PARTS_PER_CHILD` back to 2)

The win from `601b3c0`, with the loss removed. Stated in advance: pool
occupancy should rise from ~1.3 children, and if `ms/doc` did not return to
≈6.3 / ≈10.2 then admission was not the win the thread dump implied.

**Scenario.** As the baseline row — wikipedia the only collection parsing,
gutenberg embedding, pubmed idle, `PARSE_PROCESSES=11` — **except that the
corpus had moved into a stretch of real articles.** 11 min window starting
~1 min after the recreate.

Two windows, 11 min and 25 min, agreeing — the second is the one to quote.

| metric | baseline | 11 min | **25 min** | |
|---|---|---|---|---|
| **chunks/doc** | ~0.65 | 3.59 | **3.51** | the workload is ~5.4x heavier |
| pool **slots in flight** | ~1.3 of 11 (12 %) | 8.5 (77 %) | 8.1 / 8.9 / 8.5 (73–81 %) | **NOT running children — see the correction below** |
| worker tree CPU | 77 % of 1200 % | 316 % | **408 %** | |
| chunks/s of wall | *see caveat* | — | **73.3** | |
| docs/s inside batches | 54.2 | 56.1 | 69.3 | *do not compare across chunks/doc* |
| wall inside batches | 53 % | 51 % | **54 %** | **unchanged — untouched by this** |
| wikipedia rdf | 6.3 ms/doc | 11.8 | 10.9 – 14.4 | on ~5.4x the text |
| wikipedia fts | 10.2 ms/doc | 13.0 | 8.1 – 13.6 | on ~5.4x the text |
| manifest deferrals | — | 0 | **0** | |
| errors | — | none | **none** | |

**Verdict: KEPT**, but on the `py-spy dump` evidence, not on the number
this row first quoted.

### CORRECTION, same night — the occupancy metric overstated this

`parallel.occupancy()` counts **tasks in flight** (submitted and not yet
collected), capped at the pool size. `compute` submits a whole batch at
once — parts ≈ `PARTS_PER_CHILD x n` = the cap — so the slots stay in
flight through the entire straggler tail while the children that finished
early sit idle. It therefore answers *"was the pool allowed work?"*, which
is the admission question and a real one, and NOT *"were the children
working?"*, which is what the metric's name, this row, and its commit
message all claimed.

Measured directly, sampling children in state `R` at 1 Hz for 90 s:

```
1110bbbbb6222221110bb7543332221111111111111113342152103b2032205bb6411111bb0502bb1bbbb41000
mean 3.7 running of 11;  at 0 for 10 s;  >= 8 for 18 s
```

**73–81 % in flight, 34 % actually running.** Both numbers are true and
they answer different questions. Renamed to `slots_in_flight`; the log line
now reads "slots in flight".

The admission fix is still right — `py-spy dump` showed
`pipeline-wikipedia` blocked in `future.result()` and the pool provably
under-admitted — but the size of the win is not established by this row.

The throughput multiple is an **estimate, not a measurement**. Baseline
`chunks/s of wall` cannot be recovered: the container has been recreated
twice and `docker logs` only holds the current one, so it rests on 5
sampled fts lines (chunks/doc ≈ 0.65) and an assumption that about half of
the 83 batches were fts — giving ~9 chunks/s of wall against 73.3 now,
call it ~8x with wide error bars. **A future row must not be in this
position:** capture the full `chunks` totals into the row *before*
recreating anything.

**The stated falsifier fired, and was wrong.** `ms/doc` did NOT return to
6.3/10.2; by the rule written in advance this row should have read "not the
win the dump implied". It reads the opposite because `chunks/doc` — which
that falsifier did not control for — had gone from 0.65 to 3.59. Read on
raw `docs/s` alone (+3.5 % for 4.1x the CPU) this looked like a second
regression, and was within one step of being recorded as one. **A criterion
stated in advance is only as good as the normaliser it is stated in.**
Rules 3 and 4 above are the correction, and this is the row that bought
them.

**Distance to the operator's target.** The ask is the CPU constantly above
95 % — above ~1140 % of 1200 %. This row is at **408 %**, so roughly a
third of the way, and the three remaining terms are now all measured
rather than guessed:

### What the 300-second profile then showed — the three items are ONE

`py-spy record --idle --threads`, 300 s, 5,960 samples per thread. The
operator had described it from outside first: *"peaks in which all cores
are at 99 %, then the workload goes down, and up again"*, and asked whether
the single-threaded part was the GPU embedding feeder.

| thread | where it was |
|---|---|
| **pipeline-wikipedia** | **5,756 / 5,960 (96.6 %) in `compute` — blocked on the pool** |
| pipeline-wikipedia | 77 catalog `_commit`, 47 `fts.index_books` (the commit phase: **2 %**) |
| pipeline-wikipedia | selection, archive, bundle drain: **< 1 % combined** |
| embed-gutenberg | 5,954 / 5,960 blocked in `_embed_parallel` — waiting on the GPU, burning nothing |
| embed-wikipedia, embed-pubmed | 100 % idle sleep |
| MainThread, index-maintainer, stats-publisher | 100 % idle |

**No: the embed feeder is not the single-threaded phase**, and neither is
the commit, at 2 %. The only CPU consumers are the pool's children, and the
single-threaded stretches are **stragglers** — one child still on its part
while ten have nothing.

**And the three open items above are one phenomenon: the batch is a
barrier.** With `PARTS_PER_CHILD = 2` a batch cuts into ~22 parts and the
cap is 22, so `compute` submits the ENTIRE batch at once and then drains
it. There is no refill — the operator's phrase, "the problem seems to be
the refill of the work queues", is exactly right and more literal than it
sounds. One sawtooth per batch: burst at submission, decay as parts finish,
trough of straggler tail + commit + selection, then the next burst. The
"46 % outside batches" and the "77 % occupancy" are two views of the same
trough, and "parse and commit never overlap" is its cause.

So the next change is not any of the three separately. It is to stop the
pool draining between batches — overlap batch N's tail with batch N+1's
parse — and it must go out ALONE, with running-children sampling as its
measure, since slots-in-flight cannot see this at all.

Beyond that the ceiling is policy, not scheduling: wikipedia's embedding
is off and gutenberg is GPU-bound.

---

### 2026-09-23 02:55 — `8592c33`, cut the batch along its work units

One change: `parallel._partition` cuts contiguous parts on multistream
CHUNK boundaries and balances them by chunk bytes, via a new
`plugin_io.work_span` the wikipedia source implements. gutenberg and pubmed
return None and keep the equal-count cut. (Carried with it, behaviourally
inert: the `slots_in_flight` rename of `59a6b55`.)

**Scenario.** As the rows above, except the corpus stretch is lighter:
**chunks/doc 1.69** against 3.51. 9 min window, 10 min after the recreate.

| metric | previous row | this row | |
|---|---|---|---|
| chunks/doc | 3.51 | 1.69 | lighter stretch |
| **chunks/s of wall** | 73.3 | **103.7** | **+41 %** |
| worker tree CPU | 408 % | 372 % | −9 % |
| **CPU per chunk** | 5.57 | **3.59** | **−36 %** |
| wikipedia rdf | 10.9–14.4 ms/doc | **2.0** | |
| wikipedia fts | 8.1–13.6 ms/doc | **0.4** | |
| **running children (mean of 11)** | **3.7** | **1.7** | **FELL** |
| running children at 0 | 10 s of 90 | **33 s of 90** | worse |
| slots in flight | 73–81 % | 61 % | |
| wall inside batches | 54 % | 48 % | worse |
| deferrals / errors | 0 / none | **0 / none** | |

**Verdict: KEPT — and the stated falsifier FIRED.** It said mean running
children must rise well above 3.7. It fell to 1.7. Both halves are true and
they do not conflict:

* The **work** got cheaper, as simulated: 36 % less CPU per chunk, 41 %
  more chunks/s at 9 % less CPU. That is the locality half — chunks are no
  longer decompressed by two children — and it matches the simulation's
  0.72–0.89x total work.
* The **pool is idler**, because the work it was given shrank while nothing
  else changed. The bottleneck MOVED OUT OF THE POOL. A falsifier written
  in the right normaliser can still be the wrong QUESTION: "are the
  children busy" stops being the goal the moment the children stop being
  the constraint.

**Where it moved.** `py-spy record --idle`, 180 s: the pipeline thread is
still 80 % blocked in `compute` (2,873 of 3,600 samples), 19 % running. But
the children are 77 % asleep on `futex_do_wait` / `anon_pipe_read` —
waiting for work, not for disk (zero `D` state, 1.8 MB/s read). So the
parent waits on ONE straggler while ten children have nothing left to take.
`slots_in_flight` read 6.7 while 1.7 ran, which is exactly its documented
flaw: a task finished but not yet COLLECTED still counts, because results
are consumed in order.

The batch log names the shape: batches are now **20,000 documents** (the
sizer grew them as the work got cheap, to its `hi` clamp) taking
**0.9–2.6 s**, with occasional **52.5 s** and **53.7 s** outliers. Most
batches no longer fill the pool at all, and the outliers are not the large
ones.

**The balance half did NOT transfer, and the cost model is why.** Parts are
balanced by COMPRESSED CHUNK BYTES, which is a proxy for decompression
only. A 26 kB chunk can hold 55 stubs or one enormous article, and the
parse cost — wikitext, not bz2 — does not follow it. Left unfinished rather
than guessed at: the next step is to MEASURE per-part durations, which
needs instrumenting `compute`, not to invent a second proxy. The first
proxy is what this row is about.

**Distance to the target.** CPU 372 % of 1200 % against the ask of
>1140 %. The efficiency gain is real and idleness is now the whole problem:
52 % of wall outside any batch, and inside a batch one part holds the rest.
Neither is an admission or a partitioning question any more.

### 2026-10-08 — scheduled checks: the plan in the background (03 §3.2)

**The change.** A new worker thread, `scheduled-checks`
(`app/node/scheduled_checks.py`), runs `louise hold check <name> --origin
<corpus> --json` as a CHILD PROCESS at nice 10, one at a time on the node,
for each Codex collection whose snapshot has no scheduled check yet or whose
last one is a cadence old; only in a mode that parses. Nothing in the round
loop, a stage's selection or the pools changes.

**Before (measured on the node the same day, `hold check` by hand inside the
running worker; node `running`, gutenberg scanning its new snapshot,
pubmed and wikipedia embed off, the model pool serving).** Per collection, the whole
plan with its origin:

| collection | wall | peak RSS | result |
|---|---|---|---|
| gutenberg-mini-open, -certified | 1–2 s | 0.14–0.18 GB | pass |
| pubmed, before the fixes | 1,532 s | **18.7 GB** | pass |
| pubmed, after the fixes (6928c2c) | **816 s** | **2.0 GB** | pass |
| gutenberg (before the fixes) | 1,534 s | 2.6 GB | fail: 1 record changed at the origin since the build |
| wikipedia, louise-stop, deposit-granite | — | — | no snapshot: not checked |

The 18.7 GB was two defects, fixed first (6928c2c): loading pubmed's first
snapshot materialised its 39,994,988-uid delta (4.3 GB → 16 MB), and
`records-vs-origin` held every sampled line before the origin bound
(~13 GB → streamed). Worker RSS: 4.2 GB at 55 min uptime before; 2.2 GB at
15 min after (to be read again at a comparable uptime).

**Expected after.** At deploy, every Codex collection with a snapshot is due
once (none has a scheduled check yet): pubmed (~14 min, 2 GB), gutenberg
(~25 min, ≤2.6 GB), the minis (seconds), back to back, then nothing until a
new snapshot or a month. The pipeline threads keep their CPU (nice 10, a
separate process: no GIL taken).

**After (6b6e597, deployed 11:43Z).** The first round ran back to back, one
child at a time, nice 10: gutenberg pass in 1,616 s; gutenberg-744ba8430fed
and the three minis pass in 2 s each; pubmed pass in 739 s. Peak child RSS
sampled every 30 s: **1.68 GB** (the 2.0 GB measured by hand is the true
peak between samples). Worker RSS **2.26 GB at 40 min** uptime, against 4.2 GB
at 55 min before the snapshot fix. Nothing is due again until a new snapshot
or a month. Not measured: the pipeline's docs/s during the runs (only
gutenberg's rdf scan had work, too little to read a difference from).

---

### 2026-10-19 — the embed stage leaves another peer's parts to it (04 §4.5) — PREPARED, not deployed

`app/share/leading.py`; `worker_embed._backfill_rows`; `contribute.leaders` (the
cascade, read-only, shared with `shards_i_lead`). Under `embed = "all"` a
shared collection's open parts whose rendezvous leader is ANOTHER live peer
are not embed candidates here; the new walk then goes by the cursor so the
skipped head never blocks it. Review: the NAS session.

**Scenario.** Measured read-only on the Perugia peer's gutenberg manifest
(snapshot 2026-09, 1,637 parts, 79,583 documents — the node's snapshot,
byte-identical members) with three live peers at their benchmarks: this
peer 1,856 tok/s (its gate, run 9ab03cb2), the node 3,200 (modelled from
its B70 rows), the laptop 1,500 (assumed). Node mode running, gutenberg
embed off here (the stage was not exercised live).

**Before.** The node embedded every gutenberg part under "all" (its log,
2026-10-19 00:00: batches of ~900–1,500 chunks, beside two contributing
peers whose bundles would only have been checks).

**Measured (the new code's own paths, `/d/louise-work/measure_leading.py`).**
- Index build — `contribute.leaders` + the bisection tables: median
  **434 ms**, max 468 ms, for 1,635 open parts; at most once a `REBUILD_S`
  (60 s) and only when the snapshot, the live set, the coverage rows or the
  hour change. Scales with parts, not documents.
- Lookup: **0.71 µs** a document. Left to the other two: 56,597 (71 %);
  this peer leads 474 of 1,635 parts (29 %, its benchmark share 28 %).
- One backfill page: plain 0.15 ms, filtered ≤ 1.75 ms (20k-row windows),
  ≤ 0.61 ms (200k); plan `SEARCH documents USING INTEGER PRIMARY KEY
  (rowid>? AND rowid<?)`.

**Expected after (when a node runs "all" beside contributing peers).** Each
embeds about its benchmark share of the open parts; a leader that publishes
nothing within `grace_days` loses its parts to the next in line (the cascade,
noticed within an hour). To be measured on the first node that runs it:
chunks embedded per peer per day against its share, and the duplicate rate.

### 2026-10-19 — the embedder sweep honours an encoder lease (pitfall 17) — PREPARED, not deployed

`worker_publish._sweep_unheld_embedders`; `node_state.encoder_leases`;
`louise._leasing` on `share contribute` and `hold vectors build`. Found and
measured by the Perugia session, read-only, during the a894a3f contribute
pass; review: the architecture session.

**Scenario.** Perugia: gutenberg `embed = "off"`, `share contribute`
(CLI) embedding de/00041 and de/00045 with vega-qwen3-embedding-4b on
LocalAI (AMD RX 9060 XT over DXG), 11,480 chunks in 81 min ≈ 142/min,
GPU at 100 %; worker mode running, nothing else embedding.

**Before.** `/system` cpu_percent of the backend, every 10 s for 3 min
(18 samples): 2.05, 0.63, 1.05, 0, 1.04, 2.51, 1.07, 1.57, 0, 0.71,
1.03, 1.91, 0, 1.07, 1.09, 1.45, 0.76, 0 — exactly 0.0 one sample in
four while embedding. Sweep log "unloaded: idle or named by no held
collection" at 18:29, 18:31, 18:43, 18:49, 19:11, 19:33, 19:39Z (and
the 18:18 start-up run check): each a LocalAI "Backend process stopped
… exitCode=0" + `/backend/shutdown 200`, then "BackendLoader starting"
on the contribute's next request and its answer 19 s later. Cost
7 × 19 s ≈ 2.2 min of 3.4 h (~1 %) plus a fresh load each time; no
non-200, no retry, no defer line anywhere.

**The node too** (München, 2026-10-19 22:00): the node's gutenberg is
`embed = "on-demand"`, not "all" — the model its nightly contribute uses
is named by no collection that embeds everything, so the same sweep
unloads it there: contribute-gutenberg.log counts **12 cold starts
today**, and the worker log shows sweeps of vega-bge-m3 and
vega-dar-legal-it at 21:56. The commit's note that the change is inert on
the node was wrong; the lease matters on both peers.

**Deployed 2026-10-19 22:28 CEST on both peers (0624b18, München's gate:
4,756 passed).** The node at 22:32: one row, `http://192.168.178.10:30286 |
vega-qwen3-embedding-4b | share contribute pid 379 | until 22:41:02`,
renewed per batch; no new worker line kinds. One cold start remains that
is not the sweep's: the start-up run check unloads the 4B ("embed is
'lazy', not 'all'") before the contribute has its lease, and the
contribute then waits for the writer lock behind the worker's on-demand
embed unit (1 document, 337 chunks, 22:30:34) — the pause-wrapper cost
the publisher retires. Counts over the night follow.

**Perugia, after (0624b18, pass 20:31–20:41Z, stopped by SIGTERM for the
23:00 shutdown, exit 130 in 14 s).** Worker "unloaded: idle…" lines during
the pass: **0** (seven in the 3.4 h before). LocalAI "Backend process
stopped … 4b": **1**, at 20:29:34Z — the worker's start-up run check
("embed is 'off'"), before the pass; during the pass **0**. The lease row
(`host.docker.internal:30286 | vega-qwen3-embedding-4b | share contribute
pid 216`) appeared with the first batch, renewed (until 20:46 → 20:50),
and was gone 2 s after exit — released by the command. Rate over 7 min of
embedding: no slowdown seen; too short against the 143/min to be the
figure (the bundles mixed vectors of the earlier stop). The row stays
open for the next long pass and for the node's night.

**Perugia, 21:05Z: the other direction.** 24 min after the contribute
exited and released its lease, vmmemwsl at 35 % CPU and 74 % RAM with
nothing running: the LocalAI container at 200 % CPU, 12.7 GB; inside it
the idle `llama-cpp-fallback` of vega-qwen3-embedding-4b at 283 % CPU
(the HIP runtime busy-polls under dxg); `/system` for the same model:
cpu_percent 0.078, rss 62,914,560 — the VeGa wrapper's numbers. Never
exactly 0.0, so the sweep never unloaded it. Perugia shut it down by
hand (`POST /backend/shutdown`): 0.03 % CPU, 5.7 GB page cache. Fix the
same night: the sweep's idle test is the last request any process made
(`encoder_use`, written by the embeddings client), not CPU.

**The node, after — the night 2026-10-19/20 on 0624b18 (the lease; the
CLI contribute under the pause, 22:31:03 → 06:00:28, 449 min).** Cold
starts in contribute-gutenberg.log: **0** (12 the day before). The lease
row present and renewed during the pass, none after; the worker unloaded
the 4B at 06:01:46, 78 s after the pass — the intended idle unload — and
not once during the night; overnight the sweep unloaded only
vega-dar-legal-it (every ~30 min) and MedCPT after pubmed's 06:00 flip.
The pass: probed 832, mine 643, claimed 827, held 1, left_to_fetch 0,
built **88,165 chunks in 449 min = 196 chunks/min** (90,732 "to embed"
over 144 parts, the last interrupted), 150 bundles accepted and
announced (974,949 chunks in the built ones), 4 refused — all by T0's
envelope test on the node's own validated run (open issue §16 of the
review note). The row for the LEASE is complete on both peers.

**Expected after.** No "unloaded" line for a model under lease while a
contribute runs; `/backend/shutdown` only for a model no process is
embedding with; a lease a killed process left gone within 600 s; an
on-demand encoder nobody asks unloaded within two beats of its last
answer, whatever its idle CPU. Cost
of the fix: one `INSERT OR REPLACE` per batch (seconds apart), one
SELECT per settle beat over a table of a handful of rows (plan-checked:
tests/test_embedder_release.py). To be measured on Perugia over one
contribute pass: shutdown count (expect 0 while embedding), chunks/min
(expect the same 142 or slightly better). On the node: cold starts in
contribute-gutenberg.log over one night's pass (expect 0, against 12).

### 2026-10-19 — the publisher: contribute's pass as a worker stage under its lock (07 §7.8 "all p2p") — PREPARED, not deployed

`worker_publish._publisher` / `_publisher_beat` / `_publish_pass`;
`contribute.once(build=False)`; knobs `PUBLISH_BEAT_S` 300, `PUBLISH_BUDGET_S`
600. Operator's go, 2026-10-19 night ("tell me when I can run everything on
Perugia"). Review: the architecture session; the Perugia session measures.

**Why.** The worker holds a collection's writer lock for as long as it runs
it and `share contribute` needs the same lock, so a node published only
with the collection paused (the node: a cron CLI under `node pause
gutenberg`, 23:00–07:00; Perugia: the CLI loop with the worker in
acquire-only). "Run everything" on Perugia would have taken the lock, ended
the CLI loop and embedded led parts into local vectors nothing bundled.

**Scenario / before (Perugia, the CLI loop, 2026-10-19).** gutenberg
`embed = "off"`, worker acquire-only, `share contribute` (pid 524) on
vega-qwen3-embedding-4b over DXG: the a894a3f pass, 6,725 s, built 15,669
chunks in ~109 min of embedding ≈ **143 chunks/min**, 28 bundles (28
accepted, 0 refused, 28 announced), held 0, claimed 237, left_to_fetch 0.

**Expected after (Perugia under "run everything", gutenberg `embed =
"p2p"`, `share = true`, the CLI loop stopped).** The embed stage embeds
the led parts' documents by the worker's own batching (chunks/min to be
compared with the 143 of the CLI build); the publisher bundles each led
part as its vectors complete, within one `PUBLISH_BEAT_S` of the last
document, so coverage on the node's map rises in steps of a part rather
than at the end of a CLI pass. The publisher's own cost per beat: one
`once` pass with no build — `claimed_uids`/coverage reads, one records
read per probed part, sixteen challenge rows embedded per bundle — the
held path's measured costs (the row of the same day above). To be
measured on Perugia: chunks/min of the embed stage; minutes from a part's
last document to its bundle's announcement; the publisher's pass duration
and the budget hits ("interrupted at the budget" lines); duplicate bundles
(expect 0: the held path leaves out claimed rows).

**DEPLOYED on the node 2026-10-20 06:19:30 CEST (033efb7, München's
gate: 4,793 passed; staged tests 14 + 5 + 127).** The switch: cron 5
`set-embed.sh gutenberg p2p on-demand` at 06:00 and cron 6 the reverse at
22:30, both enabled; cron 9/10 (contribute + pause) disabled; gutenberg
not paused; no CLI contribute; the loader's effective mode under
`p2p`/`share = true` is `p2p`; today's one-off 08:00–17:00 window flips
gutenberg to p2p (and pubmed-v8 to all) in place of a contribute. BEFORE
for this row: the night above (196 chunks/min, 150 bundles). AFTER: the
first p2p night, with LocalAI's WatchDog lines.

**The node too** (operator, the same night): gutenberg goes from
`on-demand` + the 23:00–07:00 cron contribute under `node pause` to
`embed = "p2p"` under the worker, the cron retired. München's VRAM
check (22:4x CEST): the card holds 31.9 GiB; the 4B embedder resident
9,450 MiB; one RAG answer beside it peaks at 18.9 GiB (chat 7,441,
translator 6,424, reranker 1,664); LocalAI's watchdog threshold is 68 %
(21.7 GiB) and at 20:26Z it evicted the translator and an OpenVINO
embedder at 85 %. Embedder + chat + reranker ≈ 58 % fit; a non-English
Ask adds the translator and the 2026-10-14 pattern returns, softened.
MÜNCHEN'S CHOICE: the knob is WHEN gutenberg embeds — `embed = "p2p"`
22:30–06:00 and `on-demand` by day through the existing set-embed.sh
flip (cron 5/6 re-pointed; cron 9/10, the contribute start/stop and the
pause, retire); the mode stays run-everything, so acquisition, the
catalogue and the other collections run all day, and the quiet hours
hold. The publisher is therefore gated on `share`, not on `p2p`: the
parts the night finished leave in the morning. BEFORE from tonight's
contribute window on 0624b18 (chunks, minutes, chunks/min, bundles,
cold starts); AFTER from the first night on the publisher, and no part
bundled by both peers.

### 2026-10-20 — the bundle intake's hard split cuts by index (pitfall 18) — DEPLOYED 62a098d, measured

**Change.** `chunking._fixed_windows`: a paragraph longer than the window
is cut by index, not by re-slicing the remainder once per window; the
output is byte-identical (the old loop is the oracle in
tests/test_chunker_fixed.py). `land(cut_=…)`: the intake's one cut of
the part serves the ladder's T3 and the landing; it was made twice.

**Scenario.** Perugia (AMD RX 9060 XT, Docker Desktop over WSL2, the
leecher): gutenberg `embed = "p2p"`, `share = true`, run everything;
taking the node's bundles in while embedding its own led parts; the
ivf_pq index build (1,745 s) inside the window too.

**BEFORE (Perugia, 05:24–07:24Z on 033efb7/4e63103).** embed 58
documents, 4,406 chunks in 72 min = **61 chunks/min** (the CLI
contribute on the same card: 143); GPU GFX_ACTIVITY 0 % most of the
time; worker 98 % CPU, the busy thread `share-fetch` at ~20 user + 80
sys ticks/s, in `_fixed_windows` line 102 in both py-spy dumps; one
50-book part (38,273 chunks) from T0 warning to accepted **18 min 28 s**
(06:38:56 → 06:57:24); its twin, nothing to land, 30 s; gate waited
7,412 s / served 3,249 s; embed producer idle in `skip_test →
coverage.rows`. Here, on a Linux host: a 3.4 MB one-paragraph book
0.136 s and 1,737 minor faults before, 0.005 s and 449 after; identical
chunks.

**AFTER (Perugia, 08:55–09:55Z on 62a098d, worker up since 08:55:24Z, no
index build inside, heavy intake running the whole hour).** embed 8,305
chunks embedded + 15,446 reused = **138 chunks/min** (BEFORE 61; the CLI
143 — the stage is at CLI throughput while taking bundles in). Intake:
199 bundles accepted, 1,243,357 chunks landed 09:13:53–09:57:47Z, one
bundle every 10–15 s; 9 with a T0 WARNING (the envelope tie-breaker),
e.g. 64f89a08… judged → accepted **14 s** (warning 09:13:39, accepted
09:13:53, "0 landed, 18,518 compared: pass") against 18 min 28 s before.
Threads at ~10:00Z over 30 s while 7 bundles landed: the top four were
LanceDB's native `lance_backgroun` (1,736/1,633/1,229/987 user ticks,
14–30 sys — native writes that release the GIL); `share-fetch` not in the
top four, py-spy idle in `fetch_file` (network); sys time gone — no WSL2
page-fault storm. Gate 09:36 → 09:56Z: admitted 6,812 → 9,420, waited
+3,466 s, served +1,202 s — 1.7 s waited per 0.46 s served, the
concurrency-2 submission queue on a `parallel:1` encoder, not contention
(the stage is at CLI throughput). Publisher: 8 passes, 26 parts bundled
from vectors held here, all accepted, 0 refused; "left to the fetch" 251
→ 174. **Decision (architecture session):** the cut stays in the intake's
thread; moving it to the parse pool was the fallback if the fix left the
embed starved, and it did not. München's node, taking Perugia's bundles,
still owes its own AFTER line.

### 2026-10-20 — the node's gutenberg embeds p2p all day (operator) — asked of München

**Change.** Operator, 2026-10-20 ("queries are for testing only so far, no
production environment"): gutenberg on the node goes from `p2p` 22:30–06:00
and `on-demand` by day (cron 5/6, München's VRAM choice of 2026-10-19) to
`embed = "p2p"` all day; cron 5 and 6 disabled; cron 7/8 (pubmed-v8's
nights) untouched. The known cost is accepted: the 4B embedder (9,450 MiB)
resident all day beside chat (7,441) and the reranker (1,664) is 58 % of
the card; a non-English Ask adds the translator (6,424) and crosses
LocalAI's 68 % watchdog, which evicts models mid-answer (2026-10-14).

**Set 2026-10-20 10:18:57 CEST (08:18:57Z, München):** the file already
said `embed = "p2p"` since the 08:00 window; cron 5 and 6 disabled; the
one-off heavy-window2.sh stopped, so its 17:00 flips (gutenberg back to
on-demand, pubmed-v8 all → on-demand) will not run — pubmed-v8 stays
`all` until cron 8, both collections on the card this afternoon; cron 7/8
untouched.

**BEFORE.** The night rows above (contribute: 196 chunks/min, 150
bundles; the lease night) and today's one-off 08:00–17:00 p2p window.

**MEASURED, and ENDED by the operator.** p2p all day ran 08:18:57 →
13:09:54 CEST. The last clean hour (11:57–12:56): 11,914 chunks in 58.4
min = **204 chunks/min** on the node; Perugia's intake took the node's
bundles as fast as they came (its own 175 chunks/min beside, 93 % of the
vectors held by 12:10Z, "0 left to the fetch"). At 13:09:54 the operator
switched gutenberg to `on-demand` from the Library (one batch in the
following hour: 2,919 chunks for 5 documents a query touched), and at
14:xx confirmed it: **"München should stay silent now, on-demand only."**
The node's gutenberg stays `on-demand`; 751,795 chunks in 6,022 documents
(7 %) remain unembedded on both peers until queries touch them or the
operator says otherwise. Perugia's "slow fetch" of the afternoon was this:
nothing left to take, and nothing new made.
**AFTER.** The first full p2p day: chunks/min by hour, bundles published,
cold starts (expected 0: the embedder is held), WatchDog lines, and Ask
latency when one is asked.

### 2026-10-20 — the wikidata scan runs in the heavy windows (operator) — set, measuring

**Change.** The first streaming pass over the 20261012 dump (the pack and
the label table, resumable per 100,000 entities) runs only 22:30–06:00,
and today also until 17:00: TrueNAS cron 11 pauses the collection at 06:00
(`node pause wikidata`), cron 12 resumes it at 22:30, a one-off pause at
17:00 today. The architecture session had decided "all day" under the
operator's "no production environment"; the operator, asked by München,
kept the window: WINDOWS ONLY.

**Scenario.** The node, gutenberg `embed = "p2p"` all day beside it; the
dump already on disk (fetched and md5-checked 04:49Z, adopted by the fetch
at 11:00:30–11:04:50Z, nothing downloaded); the scan started by the
worker's discover at create, 12:57:05 CEST.

**BEFORE.** gutenberg 204 chunks/min (11,914 chunks, 11:57–12:56 CEST),
no scan.

**The scan.** 1,600,000 entities in 12 min = ~133,000 entities/min, one
core (~92 % CPU), a part every 40–60 s, the first parts the largest
(00000 357 MB, 00015 79 MB); 1.7 GB of pack after 16 parts. At ~120 M
entities: ~15 h — today's window plus two nights. gutenberg's rate
during the scan is confounded by the DAR measurement on the card; a clean
figure follows.

**Windows lifted (operator, 2026-10-20, later: "München can do the
wikidata cpu heavy lifting").** The scan runs continuously on the node
from now to its end — ~4 h of it done in today's window, ~11 h left at
133,000 entities/min — and the CPU steps after it (records build, first
snapshot, the gate's checks) run on the node too; crons 11 and 12 and the
17:00 one-off go. gutenberg stays on-demand.

**MEASURED (München, 15:06:48 CEST).** Crons 11/12 disabled (not deleted:
a flip back is one command), the 17:00 one-off cancelled; wikidata was
never paused (only pubmed is). Position: 167 parts × 100,000 =
16,700,000 entities, 5,753,591 pruned (34 %), pack 15 GB on tank
(labels.sqlite 1.10 GB + 0.32 GB WAL). Rate 16.7 M in 129.7 min since
12:57:05 = **~128,800 entities/min**, steady against the first 12 min's
133,000. ETA at ~120 M entities (the May dump's count; this dump's total
is known only at the end): ~103 M left ≈ 13.4 h → **about 04:30 CEST,
21 Oct**. The pack grows ~7 GB/h, so ~110 GB at the end; tank/louise-
corpora 790 G used, 7.32 T free. Still owed: df at the end, the build's
and the snapshot's wall clock. The clean gutenberg p2p figure does not
exist: the DAR measurement sat on the card 12:57–13:2x and gutenberg went
on-demand at 13:09:54; the only clean number is the BEFORE, 204
chunks/min (11:57–12:56).

**The pass on every core (München, 3781e8f + eb74d95, operator: "squeeze
everything from the cpu").** `pack.build(workers=)`: this process
decompresses and cuts lines (lbzip2 on the PATH, else bz2), children at
nice 10 parse and write whole chunks, this process commits in chunk
order; files, labels and the resume point byte for byte the serial
pass's (tests at four chunk sizes); a failed or hung child stops the pass
at the last commit and the process goes serial. Measured on the node,
first 120,000 entities (3,517 MB of JSON) beside the live scan: serial
43.5 MB/s; 11 processes with bz2 68.5 MB/s; 11 processes + lbzip2
**195.3 MB/s (6,663 entities/s)**; the live serial scan does ~29 MB/s.
Plan: gate eb74d95 on a gate image rebuilt from the new Dockerfile,
deploy on the node at once (supersedes "at the scan's end"); the pass
resumes at the last committed chunk (≈ entity 22–25 M). Owed: the rate
after the deploy and the new ETA.

**DEPLOYED on the node 17:17:38 CEST (678450f, image sha256:1416795f…,
gate PASSED 4,876 / 1 skipped).** The pack resumed at chunk 344 (34.4 M
entities); `lbzip2 -n 11` at ~860 % CPU through the skip phase, the box
~99 % busy, mostly nice'd. Rate and ETA follow once new chunks commit.
Same deploy, the publisher: the sweep set 27 refused own copies aside
(27, not 26: one more refused row elsewhere); served dirs now en/00219 2,
en/00043 4. The seeder's sync then deleted the set-aside tree
(state/share is the seeder's) — cf430b5 moves it to state/refused-bundles.

**Measured after the deploy (München).** 530,000 entities/min at 17:43
CEST (39.9 M of ~120 M), ~730,000/min over 17:43–17:51 (45.7 M): 4.1–5.7×
the serial 128,800. End of the scan expected ~19:30 CEST. Then the deploy
of 8710eed (PASSED, 4,882 / 1 skipped: the wikidata pack on
`derived.place`, LOUISE_CACHE_DIR=/data/cache on the node's NVMe,
refused-bundles, the union cache) and phase 2 with the label table on the
fast drive — owed: the adoption's wall clock for the ~60 GB pack and phase
2's entities/s a core against 133–179 on tank.

### 2026-10-20 — a peer leads only where it embeds and shares; a switch releases its parts (operator) — PREPARED

**Change.** The digest carries a space's benchmark only for collections
with `embed = p2p | all` and `share = true` (gossip.leads); a neighbour
whose digest offers no member of the collection is not scored (coverage
.live_peers); a mode or sharing switch in the Library asks the gossip
beat for a digest at once (node_state.request_digest) instead of at the
hour. 04 §4.5, 07 §7.8, 09 §9.9 amended. Operator's rule: "switching
embed mode from p2p to something else shall release the p2p embedding
partial job of a peer".

**MEASURED BEFORE (München, `hold vectors show gutenberg`, ~14:25 CEST;
Perugia 12:25Z).** 1,259 open parts by union on the node. Leaders: the
node 485 parts / 247,720 open chunks — on-demand since 13:09:54, so they
stall; Perugia 419 / 229,840 — embedding at 283 chunks/min (20 min);
9f7c969c… (louise-peer2 on the dev PC, embed off, share off, older code)
355 / 224,603 — it has produced no bundle ever and never will; its digest
carries a 1,477 tokens/s benchmark, which is why it leads. Without the
change these 840 parts wait `grace_days` (7) for the cascade.

**EXPECTED AFTER.** Once deployed on the node and Perugia: peer2 is
dropped from both live sets at their next recomputation (it offers no
member); the node's digest carries no gutenberg benchmark (on-demand), so
Perugia leads every open part — about 700,000 chunks, ~40 h at its 283
chunks/min — and the node takes Perugia's bundles in. AFTER numbers owed:
Perugia's led parts and chunks/min the hour after the deploy; the node's
intake of Perugia's bundles.

### 2026-10-20 — the bounty list has no leader: the embed stage walks the open parts by rank (operator) — PREPARED

**Change.** 04 §4.5 amended at the operator's word ("for the bounty list
THERE IS NO LEADER"): any peer may embed any open part; rendezvous gives
each peer the ORDER (rank 1 parts, then rank 2, …); the stage widens to
the next rank when a round finds nothing at the current one
(`leading.widen`, called by `_backfill_rows` under p2p), and starts again
at rank 1 when the live set or the coverage changes; a part is left aside
only while another producer is visibly on it (a bundle of theirs within
`3 × tokens / w`, `contribute.visibly_on`). The `grace_days` cascade on
embedding is gone (`_ranking_leader` is the first of the ordering,
information for `hold vectors show` and the publisher).

**MEASURED BEFORE (Perugia 12:25Z).** 1,062 open parts in its view: 424
its own at rank 1 (250,908 chunks pending), 638 the node's — the node on
on-demand since 13:09:54 CEST, so they wait `grace_days` = 7; the stage
skipped 3,244 of 5,994 unembedded documents as "led elsewhere"; Perugia
embedding 283 chunks/min at full GPU with ~2,750 documents of its own
left, i.e. hours from idling beside 600,000 open chunks.

**EXPECTED AFTER.** Perugia exhausts rank 1, widens, and continues on the
node's parts without a pause; the node (on-demand) and peer2 (no
benchmark, no member offered) are not in the ordering at all after the
same deploy. Owed: Perugia's chunks/min and "led parts await" over the
hour after the deploy, and the count of parts where two producers'
bundles meet (the duplicates-as-checks budget, 03 §3.6: under a tenth).

### 2026-10-20 — two jobs at a time: the embed stage works the first two parts of its order (operator) — DEPLOYED on Perugia 13:18Z (cfab45e), measuring

**Change.** Operator, 2026-10-20: "You can take up to 2 jobs at a time, it
means that upon completion of one you start the second having the time to
get another job (no idle between jobs)". 04 §4.5 amended. The rank walk of
the row above becomes a JOB WINDOW: `contribute.job_order` lists the open
parts this peer may take in the order it takes them (rank 1 first, within
a rank by its own score, highest first; parts another producer is visibly
on are not in it), `leading.build(order=…, start=…)` admits
`order[start:start + leading.JOBS]` (JOBS = 2) and leaves every other open
part for now; `leading.widen` — called by `_backfill_rows` when a round
finds nothing under p2p — moves the window down the order by JOBS; a
bundle accepted (a job done), a digest or the hour rebuilds the view and
the window starts again at the head. So while part A embeds, part B is
admitted beside it; when A's last document is done the walk continues
into B in the same round, and the next build (A's bundle accepted, A
closed) admits C beside B — the card never idles between jobs, and the
other peers see this one on at most two parts, instead of on every part
of its rank at once (the row above: 424 rank-1 parts admitted together,
walked in id order, so a second peer could only ever meet Perugia on the
part its walk was in).

**MEASURED BEFORE (Perugia 12:25Z, the row above).** 1,062 open parts,
424 at rank 1, 283 chunks/min at full GPU; the stage admitted all 424 at
once. Not yet measured: the rank walk of 99241f9 is gated, not deployed.

**EXPECTED AFTER.** The same chunks/min (the GPU is the bound, not the
selection — the window changes WHICH documents the backfill walk returns,
not how many); zero idle rounds between parts; "led parts await" counts
the parts beyond the window; two producers' bundles meet on at most the
parts a peer entered after the other's last digest. Owed: Perugia's
chunks/min, idle rounds and the duplicates count over the hour after the
deploy, and the node's `hold vectors show` leader split.

**DEPLOYED (Perugia, 13:18Z / 15:18 CEST, cfab45e — PASSED by München,
4,862 tests, 18 min 30 s; it carries 99241f9, 8cf5ead, cf6365e, 6578544
too).** Smoke: 0 failures, bit-identical live. First round 13:19:08:
"embedding 20 document(s), 2 submitted and 1 prepared at a time", rows
returned, no stall. `hold vectors show gutenberg`: 1,249 open parts,
covered 9,783,255 of 10,477,214 chunks; leader field node 721 / Perugia
528 — the node still in the ordering until its own deploy (at the scan's
end, ~04:30 CEST), which under the walk only orders Perugia's parts. The
hour's numbers (chunks/min against 283, rounds and idle rounds, parts
where two producers' bundles meet, "led parts await") due ~14:20Z.

**AFTER (Perugia, 13:18–14:18Z, read 14:18:59Z).** 8,496 chunks
embedded, 0 reused, **141.6 chunks/min** — the clean BEFORE is 138
(62a098d) and 143 (the CLI), not 283, which counted the reused-heavy
rounds right after `dev mark-embedded`: the rule costs nothing. 18
rounds, selections 1–50 documents, **0 idle rounds**, 9 "led elsewhere"
lines, 0 errors. Publisher every ~6.7 min: 2 parts bundled per pass, all
accepted and announced, "3 led part(s) await the embed stage" steady.
Duplicates: 23 bundles on 22 parts, every one a completion of a part the
node has bundles on; counting the node's copy once, 21 of 22 parts are
disjoint (en/00267: node 6,013 + Perugia 153 + 328 = union 6,494). Open
parts 1,237 (1,249 at 13:19Z), covered 9,785,118 of 10,477,214; leader
field node 721 / Perugia 516. **en/01192, resolved the same afternoon**:
a node bundle of 6,924 chunks accepted on Perugia on 2026-10-19's compare
path had no files; the union read 963 of 7,676 (Perugia's own re-signing
of the node's rows) and the walk would have re-embedded 6,713 chunks the
node holds. c993199 takes such a bundle again (Perugia 15:16Z: 60705a18
brought 5,570 chunks it did not hold), e688b89 lets the union cache see
the files arrive. **Second hour (Perugia, 15:15–16:15Z, 678450f):** 8,015
chunks, **133.6 chunks/min**, 2 bundles taken again, 0 errors; publisher
2 and 4 parts a pass, "6 led part(s) await the embed stage", 0 left to
the fetch. Union after the recompute (16:23Z): en/01192 6,931 (963 before;
the 956 shared chunks are Perugia's OWN embedding of chunks the node also
embedded — 0 of 972 rows bit-identical, cosine min 0.997850 — not
re-signed rows: the fileless row's cost in GPU time, a check),
en/00689 7,094 (7,057), en/00043 29,097 and en/00219 41,924 unchanged;
no part with an unreadable bundle left — the two "present but
unreadable" were stale entries. 8710eed deployed on Perugia 16:15Z, no
cache folder (all its drives are NVMe, operator), nothing in
state/refused-bundles.

### 2026-10-22 — gutenberg's scan signature covers the record's files (9ed5ed2)

**Change.** A book directory's cursor entry now also records the files that
decide its record — pg<id>.rdf and the form file `pick_form` chose — with
their (mtime_ns, size), so a file rewritten IN PLACE (the directory's mtime
unmoved) is seen by the next scan. Two stats more per book per scan. An
entry written before is re-examined once.

**Measured on the node** (München, read-only: `GutenbergSource.discover`
over the live origin, 79,732 book directories, against a copy of the
cursor in a scratch state dir; nothing written to a manifest):
- BEFORE (1652337, the directory alone): 3.3 s and 2.7 s a steady-state
  pass, 0 books re-examined (13.1 s cold, 2.2 s warm earlier the same day).
- AFTER, the conversion (once per peer, the first scan after the deploy):
  every book re-examined, its RDF parsed for `lang` — 1,183.5 s for the
  last 17,981 books of a run interrupted by the switch's rename, so ~70 min
  for the whole corpus at this pool's load.
- AFTER, steady state: 3.9, 3.9, 3.9, 3.8 s, 0 books re-examined. One pass
  right after the conversion re-examined 287 (staged at the conversion's
  end, not yet promoted); every later pass 0. **+0.6–1.2 s a pass.**

### 2026-10-23 — a vector index refresh writes a delta; the deltas merge past four — PREPARED

**Why.** normattiva's maintainer logged nothing 01:00–06:00 on 10-22/23; the
one refresh line of 10-22 read "196048 unindexed rows folded in (20838s)",
and the night's prune and compaction never got a turn (35k versions, 22,683
small fragments).

**Before** (München, ZFS clones of normattiva's table at 13:27, normattiva
paused, 4 cpus / 12 GiB per container, the node otherwise busy with the
records build and the worker): 8,178,785 rows, 22,691 fragments (22,683
under 10k rows), 35,172 versions, IVF_PQ 713 partitions, 591,591 unindexed.
- `optimize_indices()` (the deployed call): **404.9 s** (~0.68 ms a row);
  partitions 713 → 719 — the NEWEST index, here the base, rewritten.
- `optimize_indices(num_indices_to_merge=0)`: **93.1 s** (4.3×).
- `compact_files` 30.4 s (22,685 → 5 fragments); `cleanup_old_versions`
  887.3 s (35,174 versions, 78 GB of the table's 82 GB).
- The night itself: load 11.6 on 12 cores at 01:46, the maintainer at
  nice 10 — the 20,838 s was this call starved, not a hang.

**Measured here** (lance 9.0.1, IVF_PQ 512 partitions, dim 768): a query
(nprobes 30, refine 30) 24 ms with 1–5 indices, 36 ms at 9, 41 ms at 13;
merging four deltas 0.4 s over a 300k or a 900k base alike, merging the
base too 0.7 / 1.1 s. A no-argument `optimize_indices()` over 13 indices
merged none of them (0.4 s, 13 left).

**Change.** `refresh` calls `optimize_indices(num_indices_to_merge=0)` —
a delta over the new rows — and, past `VECTOR_INDEX_MAX_INDICES` (4), merges
the deltas (`indices - 1`), never the base. The log line names the index
count and a merge.

**After** (to fill in on the node): the first nightly refresh lines of
normattiva — seconds per refresh and rows folded in, the index count, and
whether prune ("pruned …") and compaction ("compaction started …") get
their turns the same night. Scenario to record with it: which collections
embed (normattiva p2p at night?), the node mode, the load average.

**Compaction first — measured, NOT built** (München, one clone made at
15:02 and destroyed at 15:03:48, the same 591,591-row backlog):
`compact_files` 22.9 s (22,685 → 4 fragments), then the delta 76.6 s —
99.5 s in all against 93.1 s for the delta alone. The delta is 18 % faster
on compacted fragments, the pair is not: the order stays index first,
fragments in the same pass (2026-10-14). Compaction's value is its own —
delete memory, scans, and the versions it lets cleanup drop (78 GB here).

**Still open:** the maintainer's nice under a saturated CPU, if the nights
after this deploy still show the refresh starved.

### 2026-10-24 — the records build streams its pages; the parse pool is sized from the cpu quota — PREPARED, two steps

**The defect, measured (München, py-spy 18:15–18:20 CEST, read-only).**
`hold records build wikipedia-v8` in its own container, 4-cpu quota
(`cpu.max` 400000/100000), nice 19, the deployed image. `os.cpu_count()` 12,
so `PARSE_PROCESSES` defaulted to 11: 11 children in 4 cpus. docker stats
every 8 s over 96 s: mean ~132 % (1.3 of 4 cpus). py-spy record 120 s,
`--subprocesses --idle`, 89,973 samples: 47.8 % children idle waiting for
work; per child, 7–45 % of its time parsing, two children doing most of it;
the parent 100 % in the wait for the page. Cause: `pack_slices` hands
`parallel.compute` ONE page of ≤500 documents and waits for its slowest part
before reading the next, and the batch deadline (`PARSE_TIMEOUT_S` 120 s over
the WHOLE page) threw 15 pages away in 18 h and parsed them again serially.
Rate this run: 8.15 M records in 18.8 h, ~120 rec/s (an en slice of ~300 k:
~185 rec/s; en/0M 5 h).

**Scenario.** wikipedia-v8's records build alone in its container (the
worker's other collections in theirs); slices de, en finished to
en/pages=27M; the rest of en, then es, fa, fr, it, ja, pt, ru, tr, zh.
`chunks/doc` not yet recorded for the window — read it from the build log's
part entries (`chunks` / `records`) before and after, per rule 3.

**The changes, ONE per step (scheduling.md §6, 8):**
1. *The pool size* — `config.available_cpus()`: affinity and the cgroup quota
   (`cpu.max`, v1 `cfs_quota_us`), as the JVM, Go (automaxprocs) and .NET
   read it; `PARSE_PROCESSES` defaults to it − 1 (3 here). On the running
   image the same step is `PARSE_PROCESSES=3` in the build container's env:
   no deploy, measured first.
2. *The page stream* — `parallel.compute_pages`: page k+1's parts are
   submitted while page k is with the caller (window kept full across
   pages, the admission budget unchanged, parts still cut by `work_span`);
   the timeout bounds the wait for the NEXT answer (no part answered for
   `PARSE_TIMEOUT_S`), and on a timeout only the unanswered parts are
   computed in-process. Cost tests: tests/test_parallel.py (the next page
   submitted before the caller takes this one; a stalled part costs only
   itself). Byte-identical parts: `test_pack_records_are_computed_by_the_pool`.

**Expected, unmeasured:** step 1 removes the oversubscription (the straggler
gets a whole cpu, the timeouts go); step 2 keeps the 3 children fed — together
~1.3 → ~3.5–4 cpus, 2.5–3× on the remaining ~61 M records.

**The before numbers were contended** (München, 18:40 CEST): the profile and the
hour before it ran while the wikidata pack's version-3 upgrade held 6–7 of
the 12 cores (17:13–18:35 CEST): 108.5 rec/s, 252 chunks/s, 2.32 chunks/doc.
Right after it ended (18:36 CEST, 208 s, 51 parts): 479 rec/s, 2,361 chunks/s,
4.93 chunks/doc, docker stats 100–418 %, with stretches at exactly ~100 %
(one core: the page barrier). So the BEFORE is a clean hour of en,
18:40–19:40 CEST, nothing else heavy; then step 1 (19:40–20:40, PARSE_PROCESSES=3),
then step 2 (a833c1e, 20:45–21:45), all normalised by chunks.

**BASELINE, clean (18:40–19:40 CEST; deployed image, PARSE_PROCESSES 11,
nothing else heavy).** docker stats ×12: mean 232 % (100–391; three readings
at exactly ~100 %). 382 parts, 759,764 records, 2,888,004 chunks, 3.80
chunks/doc, 230.7 rec/s, 877 chunks/s; no "[parse pool]" line. By slice:
en/28M 1.03 chunks/doc, 161 rec/s; en/29M 1.93, 233 rec/s; en/2M's first
236 k records 8.63, 357 rec/s, 3,080 chunks/s. CPU per chunk: 232 % × 3,600 s
/ 2,888,004 = 2.9 ms.

**STEP 1 (19:41–20:41 CEST; same image, PARSE_PROCESSES=3).** Mean 221 %
(101–309). 127 parts, all en/2M's next 252 k records, 689,593 chunks, 2.74
chunks/doc, 76.6 rec/s, 210 chunks/s; no "[parse pool]" line. CPU per chunk
11.5 ms — FOUR times the baseline's, on the same slice: the cost follows the
wikitext (templates, tables, refs), not the chunks, so rule 3's unit does
not normalise this build and the two hours are not comparable on
throughput. What IS comparable is the utilisation: 3 children held the same
~2.2 cpus as 11, and neither hour timed out — once the node was quiet the
oversubscription was not what capped it (it was under contention, before).
The ~100 % phases (one core: the page barrier, the serial parent) recur in
both: step 2's target.

**The fair A/B (agreed with München):** the same page range built twice in a
scratch build dir, the deployed tree and a833c1e, CPU only — wall time,
CPU-s per record and the utilisation on IDENTICAL records. That, not an hour
of a different stretch, decides step 2.

**STEP 2 (a833c1e tree, 20:41:55–21:41:55 CEST, PARSE_PROCESSES default
= quota − 1 = 3).** docker stats ×12: 300 301 302 300 194 300 308 302 307 163
301 100 → mean 265 % (100–308); readings at ~100 % (one core): 1/12 (baseline
3/12, step 1 2/12). 355 parts in en/30M–32M, 705,733 records, 1,971,340
chunks, 2.79 chunks/doc, 214.1 rec/s, 598 chunks/s; no "[parse pool]" line.
CPU-s per record: baseline 11.0 ms, step 1 31.6 ms (en/2M's heavy stretch),
step 2 13.5 ms — content-bound, not comparable across steps. Utilisation
232 % → 221 % → 265 %, and flat at the pool's ceiling (3 children) in step 2:
the stream keeps the children fed, the barrier pauses are gone, the
parent's own share is small. One cpu of the 4 stays mostly idle.

**Byte identity, fixtures (architecture, 2026-10-24).** The live staging
holds parts cut by c3a7612 (to 20:41) and by a833c1e (from en/30M on). The
same 700-record corpus (gutenberg-mini's three books ×, sizes varied so
children finish out of order), records_per_shard 60, 3 real children,
built under each tree: 12 parts, sha256 identical. Not the proof on
wikipedia's own records — the A/B's byte check is — but the paths the two
trees differ in (pack_slices' page stream, slice_of) cut the same bytes.

**Next, step 3 — the 4th child, in the A/B:** the A/B adds a third arm,
a833c1e with PARSE_PROCESSES=4, on the same 250 k records. If it holds
~400 % with no "[parse pool]" line and a lower wall time than arm 2, the
records build's default becomes the whole quota (the build's parent only
feeds and writes); the node worker keeps quota − 1 (its parent runs the
round loop and the API). That change ships with these numbers in its
commit, not before.

**THE A/B (München, 2026-10-25; origin/main e330ed5,
docs/notes/records-ab-2026-10-25/run2-*.json).** en/2M's first 250,000
records, 2,096,112 chunks, 125 parts, 4-cpu quota, nice 19, the live build
stopped:

| arm | wall s | cpu s | cpu s/record | mean util | one-core readings | min–max % |
|---|---|---|---|---|---|---|
| c3a7612 (11 children) | 761.2 | 2015.0 | 0.00806 | 265 % | 6 of 95 | 100–355 |
| a833c1e (3 children) | 629.5 | 1775.5 | 0.00710 | 282 % | 0 of 78 | 149–307 |
| a833c1e, PARSE_PROCESSES=4 | 543.8 | 1824.7 | 0.00730 | 336 % | 0 of 67 | 132–400 |
| c3dcb4c (3 children) | 622.9 | 1767.3 | 0.00707 | 284 % | 0 of 77 | 176–308 |

The parts (n, sha256, records_root, chunks_root) were identical in all
seven runs (these four and the first run's three), and no arm logged a
"[parse pool]" line.
- Step 2 is 1.21× faster than the old pool on wall time, at 12 % less CPU
  per record.
- c3dcb4c costs nothing against it.
- The 4th child is 1.16× faster on wall time at +3 % CPU per record. It
  meets two of the three rules (lower wall, no fallback). The third,
  ~400 %, it misses: it averaged 336 %, peaking at 400.

DECIDED (architecture): the 4th child is taken.
`config.build_parse_processes()` gives `hold records build` the whole
quota unless PARSE_PROCESSES is set; the worker keeps quota − 1.

The first A/B run (11:17–12:50) is VOID for speed. Its harness reached the
container on stdin, so the spawned children found no main file and
disabled themselves, and every arm ran on one core. Its parts still count
for the byte check.


### 2026-10-25 — query processing highest, corpus embedding lowest, a query's later step first (operator) — PREPARED

**Operator:** "Embedding shall have the lower priority and query processing
the highest; the subsequent steps of a query in process shall be processed
first to avoid wasting the effort spent for the previous steps."

**Change (app/rage/dispatch.py, app/engines/embeddings.py):**
- The levels are a query's steps in order: CORPUS < TRANSLATE < QUERY
  (embedding) < RERANK < CHAT (the answer). The 2026-09-19 order put query
  embedding on top and chat below the rerank. Where a query's steps meet at
  one gate, the one further along goes first.
- Corpus work stands aside ON THE WHOLE CARD while any step of a person's
  query holds the node's claim. Its next request, and the warm that may load
  a corpus encoder, wait for the claim to clear. A request already sent
  finishes. The wait is bounded by the request's own timeout (then a
  deferral, nothing on the document) and wakes on stop.
- The 2026-09-20 removal of this yield was for chat's clock (87–92 s at
  990 MHz alone). The GPU governor now holds the clock for the claim's
  lifetime; pinned, standing aside measured 64.2 s against 67.5 s.

**BEFORE (the night of 2026-10-24, München).** Scenario, corrected
2026-10-25 08:45: normattiva embedded NOTHING (embed off, nothing left). The
corpus work on vega-qwen3-embedding-4b was GUTENBERG's on-demand embedding,
of the books the campaign's own searches touched: 65 documents, 6,556 chunks
embedded and 6,330 reused, ~10.0 M tokens, EMBED_BATCH 1 at concurrency 2,
7,028 requests served in 3,035 s (0.43 s each). Also running: the
campaign's run 5 tail and the heading full search (3 arms, reranker on) from
23:04, and the records build on CPU. The GPU was at 85–86.5 % VRAM at the
reclaimer's 4 fires.
- /v1/rerank (louise-rerank-bge, parallel:1): 5,662 × 200, **130 × 500
  (2.2 %)**, all between 23:00 and 03:00 CEST. None by day (50 calls, one
  test beside 16 embedding batches).
- Queries losing their rerank: **19 % of first searches** (95/496), 3 % of
  repeats.
- Live searches: t_rerank **30.4 s** (20:05) and **42.6 s** (00:06; that
  minute normattiva sent 86 embedding calls, and 2 of the 5 reranks were
  refused).

**AFTER (to fill), same scenario:**
- the per-call 500 rate (the harness logs every refused call with LocalAI's
  body, d6ddc85);
- rerank ms per call;
- per-query misses;
- live t_rerank;
- the on-demand corpus work's documents/hour while the campaign runs: what
  corpus pays, since its requests now wait whenever a query step is live.

**AFTER (München, the night of 2026-10-27/28, 22:30–04:14; pass 3,
`/root/heading-full-results-3.jsonl`).** NOT the same scenario. The GPU was
at 230 W (the operator's order of 21:31), not 85 W. Gutenberg embedded
"all" at concurrency 2, not on demand. Normattiva embedded (0.90 chunks/s at
23:35), and wikidata's parse and the wikipedia-v8 records build shared the
CPU.
- /v1/rerank: 6,623 × 200, **14 × 500 (0.21 %)**, against 2.2 % (LocalAI
  log, 21:30Z–03:15Z).
- Queries losing their rerank on the first attempt: **9 of 496 at arm 0
  (1.8 %)**, against 95 (19 %). Counting any arm, 13 (2.6 %) against 117
  (23.6 %). All 13 are the harness's 14.4 s timeout, not a 500. After the
  retry pass, 1 is left (WQ276015/zh/284).
- Search time, arm 0, whole search: median **9.9 s**, p90 12.8 s, against
  6.9 s and 13.5 s. Rerank ms per call: not logged by the harness or by
  LocalAI's request line.
- Live t_rerank: none, because nobody searched that night.
- What corpus pays: gutenberg embedded 131 documents (0.56 chunks/s,
  **22.8 docs/h**) during the pass, and 139 (2.43 chunks/s, **79.4
  docs/h**) in the 1 h 45 min after it, with the same profile and level.
  While a campaign runs, corpus keeps about 30 % of its rate.

**Claim per step, not per query (operator, 2026-10-25: "subsequent steps
first does not mean keep the gpu unloaded for a long time").** Measured
the same morning, the deployed path with every HTTP call timed, 3 gutenberg
searches and 1 Ask:
- translation: chat 0.3–1.3 s, MADLAD 0.5–1.3 s;
- gap (a), the text legs: 1.0–2.3 s;
- query embedding: 0.08–0.1 s warm (4.4 s once, cold);
- gap (b), dense search, fusion, attach, tokenize: 0.7–1.1 s;
- 3–6 reranks of 0.3–4.4 s, 9–37 ms apart;
- in Ask, gap (c) of 2.2 s before a 5.2 s answer.
The gaps total 3.4–4.1 s per query of 11.6–16.7 s. A corpus request (one
text, 0.43 s) that starts in a gap shares the card with the next step for
at most ~0.43 s, or ~0.9 s for the two in flight. A whole-query claim
(04b4f50) would have idled the card for the gaps and deferred corpus work
for the whole query. Reverted (1b8d8cc): corpus stands aside while a step
runs and fills the gaps between steps.

Deployed together with the one-retry on a 5xx (b573be4). The per-call 500
rate is the priority's alone, because the harness counts every POST,
retried or not.

### 2026-10-25 — the parse pool keeps its children, and a stopped build leaves — PREPARED

**The defect (München, 2026-10-25 10:58–11:15 CET, read-only py-spy).**
wikipedia-v8's live build, on a833c1e's tree, did not exit on SIGTERM. Its
part was committed (en/60M part 103, 10:58:45) and main had returned. The
main thread was joining two pool manager threads in `_python_exit`, the two
queue feeders were blocked in `_send`, and no parse child was alive. It was
SIGKILLed at 11:15, with nothing lost. The causes are scheduling.md §5,
pitfall 19: CPython gh-115634 (a 3.12 pool loses the children that retire at
`max_tasks_per_child`), and a pool thrown away with `shutdown(wait=False)`
that the exit then joins with no bound.

**Reproduced here (3.12.3 against 3.13.16, which carries the upstream
fix):**
- 8 parts on 2 children retiring after 2 tasks: 3.12 answered 4 and had 0
  children left; 3.13 answered all 8;
- the watchdog's `shutdown(wait=False, cancel_futures=True)` and then a
  normal exit: 3.12 was still there after 30 s, 3.13 left in 0.1 s;
- a stream whose children retire after every part, stopped: with the
  pool shut down before its children were terminated (3.14's order), 2
  exits in 8 hung on 3.12; terminated first, 0 in 12 on 3.12 and 0 in 12
  on 3.13.

**The change (one):** `parallel._Executor` (the gh-115634 backport),
`parallel.discard` (stop a pool thrown away), and the exit stopping the
pool first. A hung wikidata pack pool is discarded the same way, and the
build's log lines are flushed.

**BEFORE (München, from build-night.log, which has no per-line timestamps,
so the counts are per run).** Every one of the 34 lines is "[parse pool]
TimeoutError: computing this batch in-process":
- the c3a7612 image, `PARSE_PROCESSES` 11 (2026-10-24 23:25 → 10-25 07:00):
  15 lines in 1,409 part lines;
- step 1 (`PARSE_PROCESSES` 3, one hour): 0 lines in 74 part lines;
- the a833c1e run (~14.3 h, up to the hung stop): 4 lines in 1,271 part
  lines, and it ENDED with no child in the container;
- earlier runs: 9, 3 and 3 lines.
A/B arm 1 (the c3a7612 image) did 250,000 records, 2,096,112 chunks and 125
parts in 1,865.5 s wall for 1,859.7 cpu-s: one core of four, which is the
serial in-process path a pool without children falls back to.

**Check before it goes live (München):** arm 4, c3dcb4c's tree on the same
250 k records. Its parts (n, sha256, records_root, chunks_root) must be
identical to arms 1–3; until they are, the build stays held.

**Scenario for AFTER:** the live wikipedia-v8 build in its container, 4-cpu
quota, `PARSE_PROCESSES` 3, `PARSE_TASKS_PER_CHILD` 500, after the A/B arms.

**AFTER (to fill):**
- "[parse pool]" fallback lines per hour (BEFORE: count them in the build
  log since a833c1e);
- live parse children every 60 s (expected: 3 throughout);
- the time from `wikipedia-build.sh stop` to exit (BEFORE: never; SIGKILL
  after 15 min);
- rec/s and chunks/s against step 1's hour, on comparable slices (rule 3).

**AFTER so far (München):** the live build restarted on c3dcb4c at 13:37:36
CET. The sampler reads 3 children at ~300 % (13:40, 13:41). The A/B arm
on c3dcb4c: no "[parse pool]" line, 622.9 s, parts byte-identical.

### 2026-10-25 — the build uses every core; the page stream refills on any answer (operator) — DEPLOYED on the build 15:20 CET

**The operator:** "Use all the cores", then "Fix it, we are wasting CPU time."

**BEFORE (München).** The build container ran at `--cpus 12`, `PARSE_PROCESSES` 12, on c3dcb4c: 223 rec/s. The cpu sat at one core (99–100 %) in many 60 s samples between 400 and 1,180 %. py-spy `--gil` on the parent showed the GIL held ~8 % of the time, so the parent's Python was not the limit. `compute_pages` was:
- a part that had answered held its slot until its page was consumed in order;
- the loop waited on the OLDEST part alone, refilling nothing meanwhile;
- it read at most three pages ahead.
So one long article in the oldest page left 11 children idle.

**The change (21da0e3, München; reviewed and merged by architecture).** The window counts only RUNNING parts. Any answer returns the loop to the top, which refills. The watchdog deadline is reset by any answer and after each yield. `PAGES_AHEAD` is 16, the memory bound. Results stay in page and part order. The cost test `test_one_slow_part_does_not_hold_back_the_pages_after_it` fails on the old code and passes now.

**A/B, 12 cpus, the same 250 k records** (parts identical to the earlier five runs):

| arm | wall | cpu s | cpu s/record | mean util | one-core readings |
|---|---|---|---|---|---|
| c3dcb4c, 12 children | 408.5 s | 2830 | 0.0113 | 693 % | 1 of 51 |
| 21da0e3, 12 children | 334.2 s | 3324 | 0.0133 | 995 % | 1 of 41 |

On 4 cpus the arms were 544–630 s. Live since 15:20: 572 rec/s and 1,750 chunks/s over the first 5 minutes, against the morning's 223 rec/s and 322 chunks/s on a different stretch. CPU per record is higher at 12 children (SMT siblings, memory bandwidth). The operator asked for throughput.

**Note (review).** A part that answered and waits for its page's turn still counts in `_held` and in the occupancy meter until consumed. That is harmless for the build, which is alone in its container, and `compute_pages` is not used by the worker. Revisit if it ever is.

### 2026-10-28 — an idle parse pool gives its memory back — PREPARED

**BEFORE (München, 17:26–17:42 CET).** The worker at 15.6–15.7 GiB and
0.65 % CPU: 12 children of the parse pool (11 workers and the resource
tracker), 10.8 GiB RSS together, ~1.0 GiB each, idle since the quiet profile
stopped parsing at 17:00 (cpu_cores 0, at the end of its unit) and through a
node pause at 17:41. They would have stayed until 22:30: the pool lives for
the process's life (`app/engines/parallel.py` `pool()`, created on first use). The
node (61 GB, ARC ~16 GB) had 18 GB available, and wikipedia-v8's first
snapshot could not start; a worker restart in paused mode gave 0.5 GiB.

**SCENARIO.** Node running then paused; wikidata parsing and gutenberg
embedding before 17:00; quiet profile from 17:00.

**The change.** `parallel.release_idle(PARSE_IDLE_RELEASE_S)` on the beat
thread, beside the shares line: when nobody has been inside the pool for
600 s (no batch in `compute`/`compute_pages`, no slot held, no `pool()`
call), it is stopped (`discard`) and the beat logs `parse pool released: N
children idle 600 s`. The next parse starts a fresh pool. loky's reusable
executor does the same with its `timeout` (300 s by default); the pool stays
the standard library's, with the gh-115634 fix. Nothing in the round loop, a
stage's selection or the admission changes. Tests: the children end and the
next pool computes the same chunks; a caller inside or a held slot is never
released; the beat carries the call.

**To verify AFTER (deploy alone, after wikipedia-v8's check):** the log line
10 min after the last parse of the quiet profile (17:00) or after a pause;
`docker stats` for the worker before and after it; no `[parse pool]` failure
line; the first parse after a release starts its children (a spawn and its
plugin caches, seconds) and the batch's ms/doc against the same stage's
before it.

### 2026-10-30 — the page stream's look-ahead in rows, not pages — DEPLOYED 17:44 CET, MEASURED

**BEFORE (München, 17:21–17:30 CET; wikidata's records build on 11959e78,
the regrouped pack, 12 children, `--cpus 12`).**
- 2,000–2,400 records/s on the `event` family: slices of 5–17 parts, parts of ~14–18 k records.
- cgroup cpu 630 % of 1,200 %.
- A child (py-spy, 60 s): 46.8 % in the pool's `get`, waiting for work.
- The parent's main thread (py-spy `--threads --idle`, 60 s): 51.3 % waiting in `compute_pages`; the rest serial (pages 9.2 %, commits 5.6 %, `close_shard` 6.1 %).
- The pool's manager thread: 66 % in select. The part writers: idle.

Both sides waiting at once is the stall: the reading had stopped at
`PAGES_AHEAD` = 16 pages of 500 rows (8,000 rows, ~4 s of this family's
work) behind one large entity in the oldest page.

**SCENARIO.** The build alone in its container. The regroup was done
(17:18). The worker was running beside it (wikipedia embedding and
compaction), in its own cgroup.

**The change.** The look-ahead is bounded in rows, `ROWS_AHEAD` = 64,000:
the 16 pages of 4,000 the held build already had, and ~30 s of wikidata's
parsing. It is the same lesson as the line cache (lessons-learned.md): a
cap in units whose size the data decides. The cost test
`test_one_slow_part_does_not_stall_the_look_ahead_past_sixteen_pages` fails
on the old code (the watchdog gave the slow part up) and passes now.

**To verify AFTER (deploy alone, the build restarted on it; it resumes from
its last part):**
- cgroup cpu % over 360 s, and a child's py-spy share in the pool's `get`, against 630 % and 46.8 %;
- records/s on a family stretch comparable to the BEFORE's;
- the parent's RSS: up to 64,000 waiting records more, a few KB each.

**AFTER (München, 17:44–17:52 CET, b53c4164, the same build restarted on it).**

| | BEFORE | AFTER |
|---|---|---|
| a child idle in the pool's `get` | 46.8 % | 16.9 % |
| cgroup cpu over 360 s | 630 % | 740 % |
| records/s | ~2,340 (`event`) | ~3,500 (`heritage`) |
| memory.peak | 13,326 MiB | 12,732 MiB |
| parent RSS | — | 804 MB |
| children RSS | — | 870–900 MB, flat |

The two records/s windows cover different families, so that row is
indicative only. The children's time is now their own work:
`canonical_doc` 53.9 % (`read_row_group` 16 %), the tokenizer 16.8 %, and
the files asked per record ~3 %. That last cost is fixed next, by
`backend.rechecked`.

### 2026-10-30 — the backfill sweep restarts on a change of coverage, not of the epoch — VERIFIED

**BEFORE (München, 18:22–18:32 CET, 6081ca8).** wikipedia's dump layer
(native ≥ 10^12):

| in_scope | rdf | fts | embed | documents |
|---|---|---|---|---|
| 1 | 1 | 1 | 0 | 18,812,062 |
| 1 | 1 | 1 | 1 | 12,127,944 |
| 1 | 0 | – | – | 19 |

So 18.8 M documents were ready for the encoder. In 10 minutes the dump
layer committed 0 of them. Three thread dumps 30 s apart found the
embed-wikipedia producer asleep in `time.sleep(WORKER_IDLE_SLEEP)` each
time, with no work() threads. The encoder gate showed ~13 % busy.

**Cause.** `_cursor_page` restarted the sweep at rowid 0 whenever the
process-wide `genesis.coverage_epoch` moved. That epoch moves when any
archive's shard goes final or applied, about once a minute while
wikipedia's layer 1 imports. Each sweep therefore began again among the
22 M rows of layer 1. Its local archive covers those rows, so they are
filtered out, and at 1 s of walk per call and 5 s of sleep between empty
calls, the sweep never reached the dump layer behind them.

**SCENARIO.** wikipedia running: genesis importing de/03x, rdf and fts
caught up. The wikidata build ran beside it in its own container.

**The change.** The cursor is keyed on the coverage it walks against (the
archive's covered ranges), not on the epoch. A shard going final changes
the ranges and still resets the sweep, since its released documents sit
below the cursor. A local archive's declared spans never change, so its
imports no longer reset the sweep. Cost test:
`test_a_local_archive_s_epoch_never_restarts_the_sweep` fails on the old
code and passes now.

**To verify AFTER:** over 10 minutes,
- wikipedia's dump-layer commits (`embed_done=1`, native ≥ 10^12) and their chunks;
- the encoder gate's busy share against ~13 %;
- the producer thread no longer asleep in the dumps.

**AFTER (München, 19:23:07–19:33:07 CET, dad4338, deployed 19:02:39).**

The first sweep after the restart still needed ~17 minutes to cross layer 1
(the next row, #104, takes that away). The dump layer was reached at
19:20:19. In the 10-minute window:

| | BEFORE (18:22–18:32) | AFTER (19:23–19:33) |
|---|---|---|
| dump-layer commits (native ≥ 10^12) | 0 | 1,590 docs / 7,616 chunks |
| layer 1 (genesis) | 38,223 / 339,862 | 47,335 / 354,950 |
| encoder gate, corpus | 478 admitted, served 83 s | 10,028 admitted, waited 466 s, served 610 s |
| producer, three dumps | asleep (`WORKER_IDLE_SLEEP`) | `_embed_parallel`'s wait with work() threads in the encoder POST and at admit; `write_pending` → `_drop_clashing_many`; refill → `held_chunks` |

- Streams: 382 / 388 / 362 / 399 / 91 documents, 1,747 / 1,597 / 1,499 / 1,602 / 1,317 chunks, 0 reused.
- Throughput: about 13 chunks/s at concurrency 2.
- One "8 document(s) deferred" warning.

The encoder is now the bound: the gate served the whole window, and
requests queue at admit. At that rate the dump layer's ~90 M chunks are an
encoder-throughput question, not a scheduling one.

### 2026-10-30 — the light compaction: small fragments merged, the book_id index caught up — VERIFIED with #106 (below)

**BEFORE (München, wikipedia's table, read-only, b53c4164 / 6081ca8).**
- Table: 145,615,272 rows in 2,523 fragments, 2,368 of them small (~500 rows each: one per flush).
- The book_id BTREE leaves 1,959,307 rows unindexed.
- One `held_chunks` for 128 documents: 2.4–3.4 s.
- The pipeline-wikipedia thread (py-spy, 60 s): genesis 81 %; its flush's Lance `delete` ≈ 32 % of the thread; `add` 4.4 %.

A full compaction was due only at 4,000 small fragments, because it
rewrites large fragments with deletions: 40–51 minutes of ~10 cores. The
book_id index followed the VECTOR refresh's 2 % threshold (2.9 M rows on
this table).

**Bench (this container).**

| table: 1 M rows indexed + 2,000 fragments of 50 rows | delete of 128 ids |
|---|---|
| before | 0.36–0.66 s |
| after the light compaction (1.3 s for 100 k rows) | 0.011–0.022 s |
| after the BTREE delta (0.2 s) | 0.009–0.031 s |

**The change.** `light_compact_due` (≥ `VECTOR_INDEX_LIGHT_COMPACT_FRAGMENTS`,
256, and the full one not due) triggers `compact(light=True)`:
- Lance's `compact_files(materialize_deletions=False)` merges the small fragments only, so no large fragment is rewritten;
- `optimize_indices(index_names=[book_id], num_indices_to_merge=0)` folds the new rows into the book_id index as a delta, merged past `VECTOR_INDEX_MAX_INDICES`.

It runs under the same `rewrite` lock as the full compaction, so writers
defer for its seconds. The full compaction is unchanged. Cost test:
`test_the_light_compaction_merges_the_small_fragments_and_catches_the_book_id_index_up`.

**To verify AFTER:**
- the first "light-compacted N small fragment(s)" line and its seconds;
- fragments and book_id unindexed rows after it;
- one `held_chunks` of 128 against 2.4–3.4 s;
- genesis's delete share of the pipeline thread against 32 %;
- genesis documents per 10 minutes.

### 2026-10-30 — the new walk's window reads the candidates, not the rows — VERIFIED

**BEFORE (München, 19:03–19:20 CET, dad4338 = #102).** #102 works, but the
first sweep after the restart needed ~17 minutes:
- 19:03–19:13: 0 dump-layer commits; the producer asleep in all three dumps.
- py-spy --locals at 19:20: the "new" cursor at pos 33,868,000 of top 80,760,101, window width 17,632, found False — ~34 M rowids in ~17 min, ~33 k rowids/s over the 1 s budgets and 5 s sleeps.
- A cold window cost 0.18 s per 20 k rowids at rowid 0, 0.013–0.04 s higher up.
- Candidates (1,1,1,0) by rowid: 88,831 in 0–5 M (all covered); 826 k in 30–35 M; ~3.4 M per 5 M bucket from 35 to 60 M.

`_BACKFILL_WINDOWED` was forced onto the primary key (`+in_scope …`), so
each window read every row it spanned. That was right for the re-index and
version walks, whose prefix is not all-equality (architecture-v2 §49). It
is not right for the new walk: all four scope columns are equalities, so
SQLite seeks the scope index on (1,1,1,0) and on the rowid range (the
index's implicit tail).

**Bench (synthetic 5 M rows, 3.4 M covered and embedded, warm cache).** The
covered region was walked in 0.56 s on the primary key and in 0.11 s on the
index. Cold and with the node's wide rows the gap is the 34 M row reads
against ~88 k candidate reads. Cost test: a 20,000-row embedded window took
220,000 SQLite steps before and fewer than 2,000 now.

**The change.** The `+` goes from the new walk's window only; the version
walk keeps the primary key. Plan-checked: `SEARCH documents USING INDEX
idx_documents_scope (in_scope=? AND rdf_done=? AND fts_done=? AND
embed_done=? AND rowid>? AND rowid<?)`, no TEMP B-TREE.

**To verify AFTER (deploy, worker restart):**
- the time from the worker's start to the first dump-layer commit (BEFORE ~17 min);
- one py-spy --locals of the producer: the new cursor's pos and width within the first minute;
- then #102's 10-minute AFTER.

**Plan check on the node's manifest** (sqlite 3.46.1, wikipedia's covered
predicate): `SEARCH documents USING INDEX idx_documents_scope (in_scope=?
AND rdf_done=? AND fts_done=? AND embed_done=? AND rowid>? AND rowid<?)`.

| window | rows | seconds |
|---|---|---|
| (0, 200 k] | 0 | 0.000 |
| (0, 2 M] | 0 | 0.001 |
| (0, 34 M] | 128 | 0.002 |
| (33 M, 35 M] | 128 | 0.000 |
| (40 M, 40.2 M] | 128 | 0.021 |

**AFTER (München, 47886d3: #104 deployed ALONE from branch
deploy/104-before-103, with #103's three files kept at dad4338).**
- The worker started at 19:42:41 CET.
- Its first wikipedia stream started at 19:42:53: 128 documents / 686 chunks.
- That stream committed at 19:44:58: "129 document(s) … 694 chunks embedded, 0 reused".

So the dump layer was reached 12 s after the start, against ~17 min
BEFORE. py-spy --locals every ~3 s through the first 75 s never caught
`_cursor_page`: the walk finishes between samples.

### 2026-10-30 — a document cut to nothing is marked with its group, never sent — PREPARED

**BEFORE (München, read-only, ~20:00 CET).** Remaining in wikipedia's dump
layer (native ≥ 10^12, in_scope=1, fts_done=1, embed_done=0):

| documents | with chunks | chunks |
|---|---|---|
| 18,809,470 | 3,052,055 | 11,406,075 |

15,757,415 of them have `chunks` = 0 (redirects). From rowid 35 M on they
are ~85 % of every 5 M bucket. Through the stream, each takes a slot and
`_load_chunks` (12 ms; 60 of 60 sampled cut to 0 chunks, 0 tokens) to end
in `mark_done`: ~53 CPU-hours, plus the stream slots and held reads. The
11.66 M already marked were marked by a one-off pass on 2026-10-23.

**The change (a rule in code, not a one-off).** `_embed_parallel`'s
`settle_empty` marks done, in one transaction per group, the candidates
that meet all four conditions:
- `chunks` = 0;
- `tokens` = 0;
- written by the current `FTS_VERSION` (a count from an older chunker is not trusted: the stale counts of task #35);
- holding no vector (the group's held read, already made).

A document that still holds vectors takes the normal path, whose delete
removes them. The backlog and every future dump are covered by the same
code. Test: `test_a_document_cut_to_nothing_is_marked_without_a_slot`, which
fails on the old code.

**To verify AFTER:**
- over 10 minutes, dump-layer documents marked with 0 chunks against those embedded;
- chunks embedded per minute (the encoder should stay the bound, now on documents with text only);
- the producer's streams: documents per stream with chunks.

### 2026-10-30 — every vector write through the registration; the light compaction first — VERIFIED

**BEFORE (München, #103's first run, ee13d64).**
- The light compaction ran where it could: gutenberg merged 1,944 small fragments of 1,958 into 19 in 3 s; pubmed merged 1,500 of 1,542 into 48 in 6 s.
- wikipedia, at 8,246 small fragments of 8,398, was past the full threshold (4,000), so the light pass was not due. The FULL compaction ran from 19:58:27 and at 20:02:57 was "skipped: Retryable commit conflict … Rewrite transaction was preempted by concurrent transaction Delete".
- The embed stood down for it as designed: 40 documents deferred, no stream from 19:58:46 to 20:03:03.

**Causes.**
1. genesis's flush and the bundle importer committed under the manifest lock alone (`vector_write_lock`), never through `vector_index.writing`. So `rewrite` neither waited for them nor held them off. This is normattiva's lesson of 10-23, on two more paths.
2. `light_compact_due` excluded the case where the full one was due.

**The changes.**
- genesis's flush and the importer's write go through `embeddings._write_lock(con, collection)`, which takes both locks. A refusal is a retryable commit conflict: genesis's pass defers (`vector store busy`) and the importer returns retryable.
- A write held off by a rewrite now WAITS up to `REWRITE_WAIT_S` (60 s) before it is refused, so a light compaction of seconds costs no deferrals.
- The light compaction runs first whenever its threshold is met; the full one is then due only if small fragments remain.

Tests:
- the light compaction runs first even where the full one is due;
- a write waits out a short rewrite and defers past a long one, as a contention;
- genesis and the importer write through the registration.

**Left open (not a defect).** Deletions are materialized only by the full pass, which now seldom runs. A trigger on the deleted fraction would make it run on wikipedia (~40–51 minutes of ~10 cores, writers held off). That is to be weighed with the operator, in a quiet window.

**To verify AFTER:**
- wikipedia's first "light-compacted" line and its seconds;
- fragments and unindexed book_id rows after it;
- held_chunks and the clash read of 128 against 0.83–1.28 s and 0.17–0.29 s;
- genesis's delete share against 32 %;
- no "compaction skipped … preempted" line.

**AFTER (München, dea059e: #106 deployed ALONE from branch
deploy/106-before-105, with #105's files kept at ee13d64; worker up 20:19:53
CET).**
- 20:25:17 "light compaction started: 9232 small fragment(s) of 9384, 145649566 rows".
- 20:25:58 "light-compacted 9232 small fragment(s) of 9384 into 203 (33s); the book_id index's new rows indexed".

| wikipedia's table | BEFORE (19:5x, ee13d64) | AFTER (20:26, dea059e) |
|---|---|---|
| fragments / small | 7,751 / 7,599 | 245 / 88 |
| book_id_idx unindexed rows | 1,374,799 | 21,130 (4 deltas) |
| held_chunks, 128 dump-layer docs (213 rows) | 0.95 / 0.83 / 1.28 s | 0.250 / 0.098 / 0.083 s |
| `_drop_clashing_many`-shaped read, same 128 | 0.29 / 0.17 / 0.24 s | 0.019 / 0.011 / 0.047 s |
| pipeline-wikipedia: genesis flush delete / add | ~32 % / 4.4 % | 15.7 % / 8.1 % |
| genesis documents per 10 min | 33,200 (18:22), 47,335 (19:23) | 71,018 (20:26–20:36) |
| "preempted" lines | 1 (20:02:57) | 0 |

vector_idx still leaves 2,189,958 rows unindexed: its own refresh, which
this change does not touch. The embed in the same 10 minutes made
1,004–1,622 chunks per stream (about 11 chunks/s), so the encoder is still
the bound.

### 2026-10-30 — the light compaction before the prune and the refresh — MEASURED (#107)

**BEFORE (München, #105's window, a6b6b71).**
- Fragments: 20:25:58 light-compacted 9,232 → 203. By 20:55:04 there were 2,029 small ones again (→ 195 in 23 s), and 339 by 20:59. They come back at ~70–80 a minute from genesis and embed commits.
- Timing: the maintainer reached the light pass only after a 253 s prune and a 305 s vector refresh (20:49:55 → 20:55:04).
- held_chunks of 128: 0.08–0.25 s just after a light pass, 0.40–0.71 s at 339 small fragments.
- The clash read: 0.01–0.05 s just after a light pass, 0.08–0.11 s at 339 small fragments.

**The change.** In `vector_index.ensure` the light compaction runs
first, before the prune and the index work. It runs once a pass, and the
full compaction is skipped in a pass that ran the light one. Test:
`test_the_light_compaction_is_not_queued_behind_the_long_passes`.

**To verify AFTER:**
- small fragments sampled every 5 minutes over 30 minutes;
- the light lines' seconds;
- held_chunks of 128, three times, mid-interval.

**AFTER (München, 27408bf, worker up 21:10:51, watched until 21:42:39).**
The light pass runs first: at 21:12:07 it merged 1,038 small fragments into
206 in 4 s, and the prune followed (21:15:39, 213 s, 2.9 GiB). Then no
index pass for the rest of the watch, because `ensure` runs once every
VECTOR_INDEX_REFRESH_S (1,800 s). Every 5 minutes, one held_chunks read and
one clash read of 128 dump-layer documents:

| time | fragments / small | held_chunks / clash read |
|---|---|---|
| 21:11:53 | 1,189 / 1,032 | 1.234 / 0.284 s |
| 21:16:59 | 712 / 554 | 0.425 / 0.041 s |
| 21:22:02 | 1,156 / 998 | 1.053 / 0.275 s |
| 21:27:07 | 1,362 / 1,204 | 1.077 / 0.331 s |
| 21:32:13 | 1,676 / 1,519 | 1.172 / 0.255 s |
| 21:37:18 | 2,029 / 1,872 | 1.752 / 0.452 s |
| 21:42:27 | 2,257 / 2,101 | 2.445 / 0.877 s |

Small fragments come back at ~60–70 a minute, and held_chunks follows them
almost linearly. The pass order is right; the cadence is wrong.

### 2026-10-30 — the light compaction on its own cadence — VERIFIED

**BEFORE:** the table above (#107's AFTER). Over its 30 minutes the table
went from 554 to 2,101 small fragments, and held_chunks of 128 from 0.43 s
to 2.45 s (mean ~1.3 s).

**The change.** Between the index's passes, the maintainer asks each table
for its small fragments every VECTOR_INDEX_LIGHT_CHECK_S (60 s;
`worker_maintain._light_compact` → `vector_index.light`). It light-compacts at 256 or
more, unless a build, refresh or rewrite holds the table. The check reads
`tbl.stats()`' fragment statistics alone, with no row count and no index
statistics. The pass itself is unchanged and still runs the light pass first.

**Expected:** at ~65 a minute the threshold is crossed every ~4 minutes,
merged in 4–6 s. Writers wait those seconds (REWRITE_WAIT_S), about 2 % of
the time. Small fragments stay under ~300, and held_chunks of 128 stays near
0.1–0.4 s.

**To verify AFTER (30 minutes, after #108's deploy):**
- small fragments every 5 minutes;
- every "light-compacted" line, with its seconds;
- held_chunks and the clash read of 128 every 5 minutes;
- genesis documents per 10 minutes, and "deferred" lines from embed or genesis (the cost: writers waiting out the merge);
- the time of one `vector_index.small_fragments` call on wikipedia.

**AFTER (München, e5e0cc2 = #109 deployed alone, worker up 21:44:42Z;
22:46:57–23:17:18 CET).**

| time | fragments / small | book_id_idx unindexed | held_chunks 128 | clash read 128 |
|---|---|---|---|---|
| 22:46:57 | 345 / 187 | 74,673 | 0.396 s | 0.034 s |
| 22:52:00 | 615 / 457 | 54,928 | 0.195 | 0.030 |
| 22:57:04 | 368 / 211 | 85,570 | 0.331 | 0.030 |
| 23:02:06 | 491 / 334 | 144,822 | 0.376 | 0.100 |
| 23:07:11 | 393 / 233 | 95,564 | 0.332 | 0.037 |
| 23:12:14 | 407 / 247 | 102,792 | 0.424 | 0.061 |
| 23:17:18 | 379 / 221 | 90,157 | 0.177 | 0.021 |

- **Light merges in the 30 minutes:** 10.
  - The first ran at the pass's start: 785 → 196 in 23 s.
  - One ran right after a 292 s vector refresh: 501 → 198 in 79 s.
  - The rest came every 2–3 minutes at 267–359 small fragments, in 1–7 s each.
- **Writers held off:** one deferral, "upstash…de/114.parquet: pass deferred — vector store busy (RewriteInProgress)" at 22:53:47. That was during the 79 s merge, past the 60 s wait.
- **Genesis documents per 10 minutes:** 36,903, then 59,267, then 88,222.
- **One `small_fragments(wikipedia)` call:** 51 ms cold, 11 ms warm.

So against #107's 554 → 2,101 small fragments and held_chunks 0.43 → 2.45 s,
the table stays at 187–457 small fragments and held_chunks at 0.18–0.42 s.

### 2026-10-31 — gutenberg's encoder with flash attention on, oneDNN's SDPA off — MEASURED

**What changed.** vega-qwen3-embedding-4b moved at 13:41 from flash attention off to on with
`GGML_SYCL_FA_ONEDNN=0` (P5 engine, run 0a80405f; approved-encoders.md). The measurement is
`fa_speed2.py`: 150 real gutenberg chunks (~3,240 characters each), one request each, the live
model and the candidate in alternating passes on the same card in the same minutes.

| pass | FA off (run b36c5912) | FA on + FA_ONEDNN=0 (run 0a80405f) |
|---|---|---|
| 1 | 2.33 chunks/s (64.4 s) | 2.23 chunks/s (67.3 s) |
| 2 | 2.32 chunks/s (64.8 s) | 2.48 chunks/s (60.5 s) |

- **BEFORE, the same harness 2026-10-31 morning:** FA off 2.0–2.3 chunks/s; FA on with oneDNN's SDPA 3.9–5.4, which was fast and not reproducible.
- **The gate's benchmark (512 calibration texts):** 1,294 → 1,500 tokens/s (+16 %).
- **The repro harness (prefixes up to 8,191 words):** −23 to −45 % a run.

**Reading.** At gutenberg's chunk length the switch is about neutral. Its gain is on long inputs.
The speed oneDNN's SDPA gave (2–2.4×) does not come back without its non-reproducibility.
gutenberg has nothing pending beyond book 673 today, so the card's share is unchanged until new
books arrive.

### 2026-10-31 — every query's reranker with flash attention on, oneDNN's SDPA off — MEASURED

**What changed.** louise-rerank-bge moved at 14:06 from the strict settings (FA off,
GGML_SYCL_ENABLE_OPT/GRAPH/FUSION=0) to FA on + `GGML_SYCL_FA_ONEDNN=0` (approved-encoders.md).
A search reranks its top 50 (05 §5.6), so a query's wait for the reranker is the row that counts.
Measured on gutenberg's real candidates (rerank_capture.py), warm unless said:

| request | strict (BEFORE) | FA on + FA_ONEDNN=0 (AFTER) |
|---|---|---|
| 40 documents, median of 9 / 45 | 3.87 s | 2.80 s |
| 56 documents | 5.32 s | 3.55 s |
| 72 documents | 7.00 s | 4.46 s |
| 50 documents, median of 10 | 5.22 s | 4.39 s (4.24–4.47 live after the move) |

The 40/56/72 medians include each load's first request, and the 50-document medians are warm.
FA on with oneDNN's SDPA gave 1.8–2.2 s for 50 on 2026-10-21, and NaN with it.

### 2026-10-31 — wikipedia's encoder requests batched by 16 (#129) — MEASURED, no gain: the bound moved

**What changed.** `batch = 16` in wikipedia's `[encoder]` (16:07:32). The node's EMBED_BATCH stays 1.
run_check refused batched writes until its gate ran at 16. The gate ran at 16:11:19 and passed
16 of 16 at 16:12:35, batch-invariant True, statement version 5, exact over 3 loads
(gate-batching.json: `embed_batch 16`). The same 10-minute production profile was run before and
after, both in the day profile with rdf/fts running and gutenberg idle (/root/measure/prod-profile*.log,
prod_profile.sh, spy_split.py):

| | BEFORE 14:34 (1 a request) | AFTER 16:15 (16 a request) |
|---|---|---|
| chunks/min, two 5-min halves | 1,149 / 777 | 739 / 1,241 |
| card busy (bge-m3's process, per minute) | 7–14 % | 1–20 % |
| embed pool threads idle | ~40 % | ~77 % |
| pool: HTTP / admission / slot wait | 15–24 / 14–24 / 13–25 % | 9–12 / 6–7 / 2–5 % |
| producer: waiting on the parse pool's results (chunks to prepare) | 24 % | 52 % |
| producer: `vector_write_lock` | — | 16 % |
| producer: `mark_done` / `settle_empty` / `clear_verification` | ~27 % | ~16 % |
| pipeline thread: the archive import (`drain_held` > `_append_document` > `flush`) | ~38 % | ~41 % |

**Reading.** Batching took the encoder off the path: the pool threads now wait for work three
quarters of the time. Throughput did not move (~960 → ~990 chunks/min, within the halves' spread).
The bound is the producer side:
- preparing the next documents' chunks, which is wikitext parsed in the shared parse pool and
  waited on half the time;
- the vector write lock, contended by the pipeline thread's archive import writing the same table;
- the per-document bookkeeping (B, being built).

The next lever is the chunk preparation. The batch stays: it is gated, exact and costs nothing,
and it is what the encoder will need once preparation keeps up.

### 2026-10-31 — wikipedia's vector table held ~142 GiB of old IVF_PQ generations — MEASURED, cause found, nothing changed

**Measured (München, read-only, 21:00 CET).** wikipedia's Lance table, 146,398,044 rows, 544.5 GB on
disk: `data/` 338,191 MiB, `_indices/` 181,084 MiB in 630 directories, 675 versions (16:56–18:59).
The LIVE indexes are 29.25 GB: `vector_idx` IVF_PQ (L2, 128 sub-vectors × 8 bits, 3 segments,
27.96 GB = 191 B/row) and `book_id_idx` BTree (4 segments, 1.29 GB). The index directories by
mtime and size:

| built | GiB | |
|---|---|---|
| 10-30 15:52, 16:06, 16:13, 16:50, 19:14, 19:38, 19:49, 20:02 | 17.7–17.9 each, 142.4 together | full IVF_PQ generations, unreferenced |
| 10-31 01:27 | 17.8 | live (8bb3fc62) |
| 10-31 14:29 | 7.4 | live delta |
| 610 smaller | 9.1 | |

**Cause.** Eight FULL index trainings in 4 h 10 min on 10-30, the day of the twins repair
(STATUS 2026-10-30: 21.9 M twin rows dropped): ~143 GiB written in that window, ~34 GiB/h.
The worker's log of that day is gone with its container (four deploys since), so which
call trained them is read from the table, not the log. The maintainer's prune leaves them:
`vector_index.prune` calls `cleanup_old_versions(older_than=2 h)` with `delete_unverified`
FALSE on purpose (a concurrent writer's uncommitted files), and Lance treats an unreferenced
file younger than 7 days as unverified. They go by themselves after ~11-06.

**The maintainer's own call, run by hand on wikipedia (paused):** 621 versions removed, 4.2 s,
13.0 GiB freed (data/ 338,191 → 326,115 MiB; _indices/ 181,084 → 180,269 MiB; _versions/
29 → 6 MiB).

**Open.** (1) Which path trained eight full indexes in four hours on a repair; a bulk drop should
train once at its end. (2) Whether to free the 142 GiB now: `cleanup_old_versions(older_than=0,
delete_unverified=True)` under the vector write lock, as `purge` does after an erase, while
wikipedia is paused and nothing writes its table — or let the 7 days pass.

### 2026-10-31 — wikidata-bge's held-line records build: the parent, then the feeding (#148) — MEASURED

**Scenario.** `hold records build wikidata-bge --records-from wikidata` (75,896,183 records, 4,009
parts cut by content), under supervise-pass, `--cpus 12`, night profile (12 cores), nice 19.
wikipedia's Lance rewrite paused after the first 15 min (ssd4 at 11 ms reads starved the build's
`commit_written` manifest UPDATEs: 2,800 rec/s beside the copy against 6,700 alone, range=8).
Rates compared on ONE slice, astronomy/range=9: wikidata's records differ in size by family and
range, so records/s across slices is not a comparison.

| | BEFORE #148 (23:00) | AFTER #148 (23:14–23:17) |
|---|---|---|
| astronomy/range=9 records/s | 4,507 | 4,297 |
| container CPU | 6.4 cores (range=8) | 8.25 cores |
| parent, py-spy 20 s at 50 Hz | busy ~100 %: `_recv` 34.8 %, `_send` 15.6 %, `dumps` 6.7 %, `commit_written` 5.3 % | busy 24 % (242 samples): `_recv` 31 %, `commit_written` 15 % of those |
| a pool child (15 s, idle included) | — | one 100 % waiting on the call queue; another busy: `held_or_parsed` 34 %, `_encode` (tokenizer, the chunk re-cut) 32.6 %, frame reads ~12 % |
| a part writer | — | 100 % idle |

**Reading.** #148 took the parent off the path (busy 100 % → 24 %) and the throughput did not
move: the pool is now under-fed. Children wait on the queue while the parent is idle, so the
bound is the task window or its ordering (`compute_pages` for held pages), not the CPU. Owed to
the architecture session: which of the window cap, the page size of held work, or the in-order
consumption leaves children idle.

**AFTER #149** (a part queued behind each child; held lookups by part; deployed 23:47, the build
resumed from its staged parts). Mid-slice, internal/range=0, 23:53:40–23:56:29: **~4,100
records/s** (692.7 k in 169 s), the container at 3.6 cores in that window. Each child at 42–56 %
over 5 s (BEFORE #149: 45–57 %). The parent's threads together busy 175 % of 20 s: `_send` 35 %,
`_recv` 26 %, `commit_written` 9 %, `dumps` 3 %. Three threads of one interpreter, so one GIL:
the parent's pipes are the shared bound again, now from both sides (feeding parts, taking
results). A slice boundary shows the parent alone (55 %) and every child at 0 % for seconds.
Not changed tonight. 946 of 4,009 parts staged at 23:57 (24 %); at this pace the build ends ~04:15.

### 2026-11-01 — wikipedia's vector table rewritten onto stable row ids (#146), indexed, swapped — MEASURED

**Scenario.** `dev rewrite-vectors wikipedia` under supervise-pass (6 cores), 146,398,044 rows, ssd4.
Then the after-swap chain without an agent (worker and web restarted, stable row ids verified,
latency measured, the old table dropped, the `lang` bitmap index built, latency again).

| step | measured |
|---|---|
| copy, alone on ssd4 (after 02:34) | 325 fragments, ~11 GiB/min; finished 02:39, 2,000 sampled rows verified byte for byte |
| `book_id` / `lang` scalar indexes | 23 s / 42 s |
| vector index | 02:40 → 09:10:51, **6 h 31 min** |
| old table dropped | 355.6 GiB; ssd4 avail 278 G at once, 97.6 G still held by the hourly snapshots until they age out |

| search latency, 36 runs | before the rewrite | swapped, no `lang` index | with the `lang` index |
|---|---|---|---|
| unfiltered, median / p90 | 86 ms / — | 144.1 / 223.0 ms | **57.3 / 91.0 ms** |
| `lang = en`, median / p90 | 2.1 s / — | 198.9 / 270.1 ms | **202.0 / 254.5 ms** |

**Reading.** The rewrite itself is what cut the English-filtered search 10×. The bitmap index
on `lang` moved the unfiltered median (144 → 57 ms; the first run follows a restart, so part
of that is warm-up), and not the filtered one.

**What cost time.**
- **Two waiters fired on the same "built" line.** They started the copy and wikipedia's re-cut
  together. The re-cut fell from 1,500 to 350 records/s beside the copy, through ssd4 read
  latency on its manifest UPDATEs. The re-cut was held behind the swap. One trigger starts one
  I/O-heavy pass; the next waits for it.
- **wikidata-bge's first snapshot OOMed 18 times at 8 GiB.** `_first_delta` holds every uid as
  a str (75.9 M, ~11 GB) and serialises ~1.5 GB of canonical JSON. It passed at 20 GiB.

**The filtered search's remaining cost** (the architecture session, measured on a 3 M-row
stable-row-id table with IVF_PQ and the `lang` bitmap): prefilter `en` 20.7 ms, `tr` 18.1 ms,
against 10.6 ms unfiltered. Postfilter with oversampling is slower (`en` 28.7 ms, `tr` 130.7 ms),
and it would change the results (overlap@20 with the prefilter answer 0.72–0.78). What remains
is the prefilter's row mask, about 58 M rows for `en` on wikipedia, which is Lance's own design.
The only lever is one vector table or index per language, a storage-layout change not worth it
at 202 ms. No action.

### 2026-11-01 — wikidata's bge-m3 embedding, one text a request: where the time goes (M1–M4) — MEASURED

**Scenario.** `wikidata` (formerly wikidata-bge) embeds nine families, 43.3 M chunks of ~120
tokens (~1.4 a document). Run sha256:92775442… on the SYCL F16 llama.cpp backend, `parallel:1`,
`GGML_SYCL_ENABLE_DNN=0`. One text a request: the gate admitted no batching for this run. The
worker keeps 2 documents submitted and the dispatch gate lets 1 request through
(`concurrency = 1`). Requests are counted from LocalAI's log, one per chunk; they match the
vector-count deltas (2,374 against 2,377). Also on the machine: the architecture's gutenberg
CPU-reference job (Qwen3-4B on CPU).

| window | chunks/s |
|---|---|
| first hour, beside the wikipedia re-cut (09:46–10:36, vector count) | 4.0 |
| M2: re-cut running, 5 min | 5.1 |
| M2: re-cut frozen (`docker pause`), 5 min | **7.9** |
| quiet profile, re-cut ended (two 5-min windows) | 7.8 / 7.3 |

**M1, py-spy of the VeGa wrapper, 60 s at 200 Hz (`--idle --threads`).** `embedding()` held
21.8 s of thread time for 283 calls:

| `embedding()` share | % | per call |
|---|---|---|
| the backend's gRPC forward | 98.8 | ~76 ms |
| receipt delivery | 0.9 | ~0.7 ms |
| digests | 0.1 | — |

The backend was busy ~36 % of the window. The rest of each ~212 ms cycle is outside the
wrapper: the worker, LocalAI's HTTP layer, the receipts GET. On 2026-10-30 wikipedia's shorter
chunks took ~42 ms in the same call.

**M4, soundness of wikipedia's `batch = 16` (since 2026-10-31 16:07:32).** 144.1 M of
wikipedia's 146.4 M chunks are the upstash archive's (`chunk_verification`), so the batch-16
writes were found as the table's tail. The archive imports stopped at 16:32 and wikipedia was
paused at 18:58. Each sampled vector was re-embedded alone through `embed_chunks` and converted
as the writer does (`np.asarray(v, dtype=np.float16)`):
- the last 2,000 rows: **0 differ**;
- 2,000 spread over the last 180,000 rows (119,626 of them this encoder's, written 16:32–18:59):
  **0 differ**.

The comparison is at the stored f16, which is what the artifact holds.

**Reading.**
- The bound is not the card. Frozen, the CPU contention of the re-cut cost a third of the
  rate (5.1 → 7.9).
- The quiet profile does not halve this embed, unlike wikipedia's. Wikidata's producer reads
  held records and needs no parse pool.
- With the re-cut finished, ~7.5/s puts the nine families at ~67 days.
- A changed `[encoder] concurrency` is a run new to the peer: the worker re-ran the gate for
  8 min before writing again, which is correct. The first M3 counted that gate as zero
  throughput.

**M3, the encoder's `concurrency` (the dispatch gate's admissions; the server stays `parallel:1`
and runs one sequence at a time).** Quiet profile, re-cut ended. Each count is taken after the
gate the change triggered had passed:

| `concurrency` | requests (chunks) / s |
|---|---|
| 1 | 7.3 / 7.8 (5-min windows), 8.3 (clean, 11:41–11:46 UTC) |
| 2 | 10.7 |
| 4 | **15.9** (worker: "4 submitted"; its gate at 12:31:19, 16/16, median 1.000000, batch-invariant True) |

**What changed.** At 12:46:45 wikidata's `[encoder]` was set to `concurrency = 4`, with
`device = "gpu"` declared because concurrency > 1 would otherwise read as a CPU encoder. The
nine families now take ~31 days instead of ~60. Queued requests hide the overhead outside the
forward that one request at a time leaves bare. At 15.9/s the forward can take at most ~63 ms,
under M1's 76 ms at one in flight, so part of that 76 ms was itself latency, not compute.

**AFTER, measured.**
- No gate ran: the statement at 4 was already held. The worker reads "4 submitted".
- 4,967 requests in 11:51–11:56 UTC, **16.6 chunks/s**.
- **Bytes:** the last 1,500 vectors written at 4 (documents updated 12:53:27–12:57:05) were
  re-embedded one text at a time, as M4 did: **0 differ** at the stored f16.

### 2026-11-01 — wikidata at batch 16, and wikipedia's GPU share (the operator's question) — MEASURED

**Scenario.** bge-m3, one SYCL F16 llama.cpp process serving both collections, `parallel:1`. The
card's busy share is that process's (`/root/measure/gpu_busy.py`: DRM fdinfo cycles). Rates come
from the worker log's batch totals (`embed_rate.py`), the worker's CPU from its cgroup
(`/sys/fs/cgroup/docker/<id>/cpu.stat` on TrueNAS, not `system.slice`). Day profile (8 cores).

| window | card busy / min (corrected from fdinfo ×2, saturation test 18:2x; fdinfo read in brackets) | wikidata chunks/s | wikipedia chunks/s | worker CPU |
|---|---|---|---|---|
| wikidata at batch 16 alone, first 15 min after its gate (vector-count slope) | — | 42.0 | paused | — |
| A: wikipedia alone (14:22–14:32) | 16–42 % (8–21) | paused | 32.0 / 18.7 | — |
| B: both (14:34–14:44) | 50–72 % (25–36) | 32.9 / 19.9 | 11.9 / 7.0 | — |
| C: wikidata alone at batch 16 (14:46–14:51) | 72–80 % (36–40) | **57.0** | paused | 0.96 cores |

**What changed.**
- wikidata's `[encoder] batch = 16`, under `concurrency = 4`. Its gate re-ran (16/16, median
  1.000000, batch-invariant True).
- **Bytes:** the last 2,000 rows written at 16 were re-embedded one text at a time: **0 differ**.
- **The day's path:** 4.0 → 8.3 (c1) → 16.6 (c4) → 57.0 chunks/s (c4 + batch 16).

**Window A's producer, py-spy 60 s at 100 Hz, `--idle`** (`spy_split2.py`, `spy_acquire.py`,
`spy_upsert.py`):
- **The producer thread:** waiting on in-flight results 62.6 %, chunk preparation 16.6 %,
  bookkeeping 9.6 %, vector write 5.5 %.
- **Its pool:** `_worker` idle 23.0 %, the SUBMITTED slot semaphore 22.1 % (`worker.py:1582`:
  the prepared document waiting for a slot, by design), HTTP 19.2 %, `upsert_book` 16.6 %.
  Of `upsert_book`: `_rows_for > check_write > statements_for_space` 87.6 %, which re-lists and
  re-reads the run statements from disk per document; `check` 10.4 %; Lance `add` 0.2 %.
- **Lance's version history:** 4,409 commits in 10 min. 2,224 added ~503 rows each and 2,165
  removed ~503: +1.106 M / −1.092 M rows. The pipeline thread's genesis re-import after the re-cut
  did it: 22 upstash parts, 1,089,033 vectors, 188,644 documents in the window, 0 mismatches.

**Reading.**
- Neither the card (≤40 %) nor the CPU (<1 core) bounds wikidata at batch 16: the bound is
  latency per request.
- wikipedia's write path is not a lock. It is the per-document statement re-read, and the
  genesis churn shares the table's writes.
- Levers, all handed to the architecture session:
  - cache the statements on their directory's mtime;
  - skip a genesis rewrite of identical bytes (RULE 1);
  - then concurrency or batch steps, gated.

### 2026-11-01 — #162 (own statements first; genesis skips byte-identical re-imports) — MEASURED AFTER

**Scenario.** 17:12–17:22, wikipedia and wikidata both embedding. Day-or-night: the full-speed override
(night profile, 12 cores) was in force. gutenberg paused and held. No CPU reference or gate on the card.
The same harness as window A (`prod_profile_tag.sh`, py-spy 60 s at minute 2, `lance_commits.py`).

| | BEFORE (window A / B, 14:22–14:44) | AFTER #162 |
|---|---|---|
| wikipedia table commits | 441 / min (2,224 add ~503 rows, 2,165 remove ~503) | **5.5 / min**, all additions (median 188 rows) |
| rows in 10 min | +1,106,191 / −1,091,552 | +10,650 / 0 |
| genesis in 10 min | 22 parts, 1,089,033 vectors rewritten | 8 parts, 130,885 vectors read, none rewritten |
| wikipedia chunks/s, beside wikidata | 11.9 / 7.0 | **17.4 / 16.7** |
| wikidata chunks/s, beside wikipedia | 32.9 / 19.9 | 13.4 / 26.5 |
| card busy (bge-m3 process) / min, corrected from fdinfo ×2 (saturation test 18:2x) | 50–72 % (fdinfo 25–36) | 30–68 % (fdinfo 15–34) |
| the pool's `upsert_book` share | 16.6 % (`statements_for_space` 87.6 % of it) | 3.8 % (`check_write > statements` 22.6 %, `> check` 71.2 %) |

**Reading.** The rewrite churn is gone: 80 times fewer commits, and the table now grows only by
what is embedded. wikipedia's rate beside wikidata rose 1.5–2.4×. The per-document statement re-read
fell from ~14.5 % of the pool to ~0.9 %. wikidata's first half was low: it was 35 minutes after its
own re-gate and still beside wikipedia's catch-up.

### 2026-11-01 — step 1 BEFORE: wikidata alone at batch 16 / concurrency 4 (5b83a25 deployed) — MEASURED, the new instrument blind

**Scenario.** 17:41–17:56, wikidata alone; wikipedia, pubmed and normattiva paused for the window,
gutenberg paused and held. 5b83a25 (#164 instruments, #165 GPU_PROBE_URL to the worker, #166 the gate fix)
deployed at 17:33. Full-speed override in force (night profile, 12 cores). Nothing else on the card.

| measure | value |
|---|---|
| wikidata chunks/s (worker log) | **62.3** (56,458 chunks, 53,203 documents in 15 min) |
| card busy per min, corrected from fdinfo ×2 (saturation test 18:2x) | 90, 88, 82, 86, 84, 86, 86, 84, 86, 86, 84, 86, 76, 74 % (`gpu_busy.py` read half: 45 … 37 %) |
| worker CPU (cgroup) | 0.77 cores |
| `schedule-report --gpu`: held (gate's served seconds/min) | wikidata ~200/min (2,883 in 15 min) |
| `schedule-report --gpu`: busy, gaps, lost | **invalid**: 0.0 % busy, gaps 60 s/min |

**The instrument is blind.** The 5-minute cross-check read 31–37 % with gpu_busy.py and 0.0 % from the card
record. gpu-probe (`pid: host`, root, `CAP_PERFMON` only) gets "Permission denied" on
`/proc/<pid>/fdinfo` of the backend process. Reading another process's fdinfo needs ptrace-read access
(`CAP_SYS_PTRACE`), so the probe counts no DRM client and reports `"engines": {}, "processes": []`.
The host reads 2 DRM fds on the same process. Nothing was changed. The gaps at the 120 s stream
boundaries cannot be seen until the probe can read fdinfo, so this row is redone once it can.

### 2026-11-01 — the card's busy figure: the PMU, and fdinfo reads half on this card (saturation test 18:2x) — MEASURED

76964d2 (#169) reads the B70's busy from xe's perf PMU (`xe_0000_03_00.0`, engine-active / engine-total
ticks, CAP_PERFMON only). To settle the PMU (~70 %) against fdinfo (~33 %) seen at 18:00, every collection
was paused (gutenberg held) and ccs0 loaded on its own: 4 loops of one ~8 k-token text on vega-bge-m3 through
the vouched path, 63 requests in 128 s, 0.49 requests/s.

| | perf ccs0 | `/busy` (PMU) | fdinfo (`gpu_busy.py`) |
|---|---|---|---|
| saturating load, 2 min | 91.8 %, 92.1 % | mean 90.4 % (131 samples) | 45 %, 46 % |
| idle, 1 min | 0.0 % | — | 0 % |

**Reading.** fdinfo's client cycles are halved on this card and kernel; the PMU is the truth and does not
overcount at idle. Every fdinfo figure this afternoon is ×2: the tables above are corrected, with the fdinfo
reading in brackets. So "neither the card (≤ 40 %)" in the 14:5x reading means ≤ 80 % on the PMU.
**The copy engine:** under load, bcs reads the same as ccs within a few tenths, both in perf (18:29: bcs 78.4 %,
ccs 78.3 %) and in the probe. The Level Zero copy context is resident and counted active, so step 1's figure
is ccs alone.

### 2026-11-01 — step 1 BEFORE: wikidata alone at batch 16 / concurrency 4, on the PMU — MEASURED

**Scenario.** 18:28–18:43, wikidata alone. wikipedia, pubmed and normattiva paused for the window; gutenberg
paused and held. 76964d2 deployed. Full-speed override (night profile, 12 cores). Nothing else on the card.

| minute (UTC) | ccs | bcs | gaps | lost |
|---|---|---|---|---|
| 17:29 | 77.4 % | 77.6 % | 0 s | 13.5 s |
| 17:30–17:42 | 80.5–83.9 % | 80.9–84.3 % | 0–1 s | 9.4–11.5 s |
| all (885 s recorded) | — | 82.1 % (busiest engine) | **1 s (0.1 s/min)** | **158.7 s (10.8 s/min)** |

- **wikidata:** **78.8 chunks/s** (71,316 chunks, 68,322 documents in 15 min); held ~200 s/min.
- **Worker CPU:** 0.76 cores (cgroup).
- **`gpu_busy.py` beside it:** 40–43 %, i.e. 80–86 % ×2, agreeing.

**Reading.** The card is ~82 % busy with wikidata alone and there are no idle gaps of a whole second, even at
the 120 s stream boundaries (gaps 0.1 s/min). The missing ~18 % is lost INSIDE the seconds, between requests.
Lever 1, which removes the drain at the stream boundary, has little visible to recover here. The 18 % is the
request turnaround at 4 in flight × 16 texts.

### 2026-11-01 — step 1 BEFORE: wikipedia alone at batch 16 / 2 lanes, on the PMU — MEASURED

**Scenario.** 22:32–22:47, wikipedia alone. wikidata, pubmed and normattiva paused for the window; gutenberg
paused and held. a43f5d8's code was live (lever 2 not yet deployed). Night profile, 12 cores. wikipedia's
`[encoder]` has batch 16 and concurrency 1, so it gets 2 requests in flight (`max(EMBED_PLUGIN_SLOTS = 2,
concurrency)`). Disturbance: my own `find`/`grep` read the tank and the model weights from 22:39 to 22:43.
Those minutes (21:39Z–21:43Z) read 40.8–48.3 %, against 43.9–51.0 % for the others.

| minute (UTC) | ccs (busy) | bcs | gaps | lost |
|---|---|---|---|---|
| 21:32 | 54.5 % | 43.6 % | 0 s | 11.5 s (partial minute) |
| 21:33–21:47 | 40.8–51.6 % | 49.2–61.0 % | 0–8 s | 29.7–35.5 s |
| all (887 s recorded) | **46.5 %** | — | **37 s (2.5 s/min)** | **474.9 s (32.1 s/min)** |

- **wikipedia:** **29.5 chunks/s** (26,565 chunks, 8,883 documents in 15 min); held 795 s of 887.
- **Worker CPU:** 6.10 cores of 12 (cgroup).

**Reading.** Work was waiting for the whole window (`waiting` 60 s every minute). The card was still idle more
than half of each second: 32 s/min were lost between requests, against wikidata's 10.8 s/min at 4 lanes. The
whole-second gaps are 2.5 s/min, so the loss is the request turnaround at 2 in flight, not stalled
preparation. The worker used 6.1 cores to prepare it. Unlike wikidata, bcs reads ABOVE ccs here (by 5–13
points).

### 2026-11-01 — step 1 lever 2 AFTER (#174, requests filled across documents): wikidata and wikipedia alone — MEASURED

**Scenario.** ea8de53 deployed at 23:07; it is #174 plus changes that move no throughput (#179–#181 and the
settings-stamp fix). Each collection ran alone for 15 min: wikidata 23:13–23:28, then wikipedia 23:30–23:43.
The others were paused for each window. Night profile, 12 cores. The recipes were unchanged: wikidata batch
16 / 4 lanes, wikipedia batch 16 / 2 lanes.

| | busy (ccs) | gaps | lost | chunks/s | worker CPU | texts per request |
|---|---|---|---|---|---|---|
| wikidata BEFORE (18:28) | 82.1 % | 0.1 s/min | 10.8 s/min | 78.8 | 0.76 | — |
| wikidata AFTER | 81.5 % | 0.1 s/min | 11.1 s/min | **91.5 (+16 %)** | 0.75 | 6.6 (13,170 in 1,981) |
| wikipedia BEFORE (22:32) | 46.5 % | 2.5 s/min | 32.1 s/min | 29.5 | 6.10 | — |
| wikipedia AFTER | **57.3 %** | 0.3 s/min | 25.6 s/min | **40.5 (+37 %)** | 6.04 | 15.9 (5,255 in 330) |

- **wikidata:** 82,327 chunks and 76,388 documents in 15 min. 4,258 wikipedia chunks were finished in the
  window's first seconds (its unit in flight at the pause).
- **wikipedia:** 36,477 chunks and 10,078 documents in 15 min.

**Reading.** On wikidata the card's busy figure did not move, but each busy second embeds more chunks: the
requests now fill across documents (6.6 texts on average, up to 16). On wikipedia, requests are now full
(15.9 of 16). Busy rises 11 points, the whole-second gaps nearly vanish (2.5 → 0.3 s/min), and chunks/s rise
37 % on the same CPU. wikipedia is still at 57 %, because the loss inside the seconds remains (25.6 s/min) with
2 requests in flight. That is the request turnaround wikidata hides with 4 lanes. Lever 2 needs no CPU.

### 2026-11-02 02:24 — CPU 12 cores in every profile (operator) — CONFIG

The operator: "Use 12 CPU cores even in the quiet hours, I installed a new CPU cooler that is much more silent"
(#190). The node's platform.toml now gives quiet 12 cores (was 0) and day 12 (was 8); night stays at 12 and the
GPU levels are unchanged. The worker's applier read it within 30 s: `node_profile.cpu_cores()` gives 12 at
07:00, 09:00, 12:30, 17:00 and 23:00. The cron's node-period.sh is the repo's copy: the build starts at 12
cores by day and restarts at 12 in quiet. Backups: `platform.toml.bak-20261102-cpu12` and
`node-period.sh.bak-20261102-cpu12`.

**For the rows.** Every row before 02:24 was read in the night profile (12 cores), so on this side of the
change. The step-1 BEFORE rows still to come (gutenberg, pubmed, normattiva) and lever 3 are read after it.
A window in a quiet or day period then has 12 cores, not 0 or 8.

### 2026-11-02 — a CPU twin beside the card's embedding halves it — MEASURED

**Scenario.** harrier-oss-v1-0.6b (f16, `vega-llama-cpp-p5`, `parallel:1`, threads 6) embedding the gutenberg
bakeoff pool (G1, one request in flight, node acquire-only, the card to itself) while gutenberg's CPU reference
ran on the CPU twin (`vega-qwen3-embedding-4b-cpu`, 416–540 % CPU) until it was docker-paused at 09:13:35.
Rates from G1's timestamped progress lines; tokens counted with harrier's tokenizer.

| window | CPU twin | texts/s | tokens/s | mean tokens a text |
|---|---|---|---|---|
| 08:02–09:00 (texts 512–19,968) | running | 5.63 | 5,152 | 914 |
| 09:14–09:52 (texts 24,064–53,621) | paused | **12.84** | **10,931** | 851 |
| raw backend, same model and env, one request in flight (10:06) | paused | 12.27 | 11,325 | 923 |

**Reading.**
- A CPU-twin pass on the node halves the card's embedding throughput. The SYCL backend's host threads, LocalAI
  and the VeGa wrapper share the 12 cores with it.
- VeGa's own cost against the raw backend is ~3–4 % (about 3 ms a text). An average over both windows had
  suggested 35 %. The test harness agrees: 3.7 ms a request, 6.71 against 2.97 median, the wrapper's hop
  ~1.8 and the receipts GET ~1.8 (`louise dev embedder-profile --stages` over tests/vega's real wrapper,
  300 texts of ~4,080 characters).
- Every CPU reference is scheduled where the card's work does not matter (night, or with nothing embedding),
  or the card's numbers taken beside it are not the card's.

### 2026-11-03 — a local archive's demand announced, not re-walked — BEFORE (deploy pending)

**Scenario.** b7538039, node running; wikipedia fts running, its embedding off (`embed = "off"`, wikipedia.toml);
gutenberg embedding off; pubmed and normattiva embedding; wikidata off. wikipedia's archive
upstash-wikipedia-2024-06: 1,447 shards, all `applied`; 14,625,633 candidate documents (in scope, fts done,
not embedded).

**BEFORE** (München, 04:05–04:07, py-spy `--subprocesses --idle --threads`, 120 s; the profiler lagged 47 s,
so the shares are indicative; CPU from /proc):
- pipeline-wikipedia thread: waiting 51 %, running 49 %. Its largest own-time line: **23.5 %
  `_walk_candidate_shards`** (genesis.py:592, the page fetch), 27.3 % inclusive.
- the walk, run by hand on the worker's own code: 0.17–0.29 s, 0 shards, 0 uids, 395 straddlers released.
  Every 10 s (`_DEMAND_TTL_S`) it re-read the SAME first 65,536 of the 14.6 M candidates from rowid 0, so its
  cost tracked the cap, not the work. Inside the worker it cost ~2.3 s a walk against 0.2 s alone. Two possible
  causes, not separated: the per-row GIL hand-back beside a busy main thread, or both threads that drain a
  local archive walking.
- parse-pool children: 7.8 cores (55–92 % each), 34.5 % of their pool-thread samples waiting for a task.
- fts per document (OLS on the log, AFTER window of the b7538039 deploy): 28.3 ms/doc [26.1, 30.5], per chunk
  0.18 ms [−0.44, 0.81].

**The change.** The seed walk reads one rowid window (65,536) from a cursor per step, paced to 5 % of the
thread, and stops at the table's end. It prefilters `path LIKE '%.parquet%'`, so dump pages never reach
Python. The fts stage announces the documents it indexed, and they are placed by primary key. An import drops
its shard's demand, and a demand is re-checked by primary key before its ~10 s read. A finished seed starts
again after an hour, so an edge the announcements miss costs one paced probe.

**AFTER, first deploy (#255/#256, 0e062598, 04:40–05:12) — a REGRESSION.** wikipedia fts ~8× slower:
7,921 documents in 32 min, against ~58,000 in 30 before. py-spy put 89.4 % of the pipeline thread in
`_by_uid`. With 500 uids in the `IN` list and no `sqlite_stat1`, SQLite planned idx_documents_scope, not the
uid key: 11.8 s per 500 uids. The plan test had used 2 uids (scheduling.md §5, 20).

**AFTER (#257, a1837f8c, 05:27:34–05:59:35, München).**

| | thread waiting / running | walk's own time | fts docs/s (wall) | chunks/s | chunks/doc |
|---|---|---|---|---|---|
| BEFORE (b7538039, 02:53–03:22; py-spy 04:05) | 51 / 49 % | 23.5 % | 29.0 | 160 | 5.48 |
| regression (0e062598) | 8 / 92 % | 89.4 % (`_by_uid`) | 4.1 | 25 | — |
| **AFTER (a1837f8c)** | **82 / 18 %** | 3.3 % (the seed, paced to 5 %) | **30.7 (+6 %)** | **177 (+11 %)** | 5.76 |

- The 500-uid lookup on the live manifest: 0.30 ms with the uid key, against 11.8 s.
- The pipeline thread now waits on the parse pool 82 % of the time, so the pool is the fts limit. Its
  children spend their time decoding record JSON and reading parts (04:05 profile).
- The OLS fit gave nothing here: docs and chunks per line correlate at 0.994, and R² came out negative.
  The wall rates are the row.
- The seed restarted at rowid 0 on each deploy (04:39, then 05:26), and its end was not in sight after
  33 min. Its cursor is now saved beside the manifest every 100 windows, and a progress line gives the
  pace and the time left.
- Genesis imports: none in the 33 min. Before, they came every 1–2 h (es/042), so this is still to be
  read.

## 2026-11-06 — a record lookup reads the true part first (wikipedia fts)

**Scenario.** Node running (night profile, 12 cores; the quiet profile's acquire-only mode was lifted at
23:25 by the operator). wikipedia: 11.13 M documents unparsed (`rdf_done=0`), 41.79 M done; embed off.
gutenberg, normattiva and pubmed are caught up; a chat_eval run uses the card in its own container.

**BEFORE (d7edb693, 23:03–23:43).** wikipedia fts 21.9 docs/s wall, 44 chunks/s, 2.03 chunks/doc,
54 ms/doc in `unit costs`. py-spy (23:30): the pipeline thread waits on the parse pool 85 % of the time.
Four children, 30 s each: ~70 % of their working time in `pack.records.read_index` (JSON decode of a part's
index), reached from `record_source.lookup`.

**Cause.** Each of wikipedia's 188 slices holds both layers (wikivec ids ~10^10, dump ids ~10^12), so one
part per slice straddles the gap and its range claims nearly every id. 166–167 parts claimed each pending
document, and `lookup` tried them in snapshot order. With 64 indexes cached per child, each try was a fresh
decode: 31,800 index reads for 300 documents, 145.6 ms a lookup.

**The change.** `Snapshot.lookup_order` gives the same candidates narrowest range first (width in ranks
among the snapshot's bounds). The bounds are keyed once per snapshot and order. `record_source.lookup` and
`ask/works.py` (both stop at the first part holding the uid) use it. Same records: a uid is in one part.
Measured on the live manifest, 300 pending documents, both runs all "fresh": **145.6 → 7.9 ms a lookup,
31,800 → 1 index read.**

**AFTER (d2d312e6 = main fe71cd1's tree, deployed 00:10, measured 00:10:24–00:40:17).** Same profile and
mode. Beside it: the chat_eval whole runs on the card, and from 00:24 the wikidata embedding.

| | fts docs/s (wall) | chunks/s | chunks/doc | fts ms/doc (`unit costs`) | parse pool in flight |
|---|---|---|---|---|---|
| BEFORE (d7edb693, 23:03–23:43) | 21.9 | 44 | 2.03 | 54 | 84 % |
| **AFTER (d2d312e6)** | **503.2** | **2,595** | 5.16 | **1.1** | 51 % |

- The windows cover different parts of the corpus (2.03 vs 5.16 chunks/doc), so by the §6 rule `ms/doc`
  is the number: 54 → 1.1 ms a document, about 49× better.
- At ~500 docs/s, the 11.13 M unparsed documents take ~6 h, against ~5 days before.
- The pool now has free slots (51 % in flight). The limit has moved to the commit: "indexed 3,392 documents /
  20,004 chunks in one commit (7.8 s)". That is the next thing to read if this pace matters.

## 2026-11-07 — wikipedia fts: the marks in one statement by rowid, the next batch parsed while this one is written — BEFORE (deploy pending)

**Scenario (BEFORE, München, on the live node after #340).** wikipedia fts at ~503 docs/s wall; batches stop at the
20,000-chunk cap (244 batches in 20 min: a median 20,002 chunks, 3,392 documents; "commit (Xs)" median 3.2 s, max
48.1 s). py-spy, pipeline-wikipedia, 60 s, 1,197 samples: **52.4 % waiting on the parse pool** (`stage_fts` <
`fts_for_rows` < `parallel.compute`), **37.6 % in `_mark_indexed`** (one `UPDATE … WHERE uid=?` per document, ~0.75 ms
each on the 53 M-row manifest), **7.0 % in `entities.write_tags`**, 1.5 % in the tantivy add and commit. One after the
other: the children idle while the thread writes.

**The change (one deploy, `FTS_OVERLAP=0` turns the second half off without a redeploy).**
1. The marks: one `executemany`, `WHERE rowid=? AND +uid=?` (the peer queries now select `rowid AS rid`), sorted by
   rowid, marks before tags; the tags: one delete and one insert statement for the batch (`entities.write_tags_many`).
   The same columns and values (tests/test_fts_overlap.py holds main's per-document writes as the oracle).
2. The look-ahead (app/node/lookahead.py): once batch k's parse is in hand, batch k+1 — k's unwritten rows (the peers past
   the chunk cap, their parse CARRIED instead of thrown away; failed peers, parsed again) and then the pending rows
   after k's last rowid (`_FTS_NEXT`) — goes to the pool on a daemon thread, before k's index commit and marks. The
   next round takes it only if it starts at the round's own row, after re-reading its rows by rowid; a changed row is
   parsed again, never written from the old parse. Only on a pipeline thread, with a pool and no binding profile, not
   after a stop or under a mode that holds parsing.

**Synthetic, measured here** (4 vCPU VM, idle; real schema, 4 M wikipedia-shaped rows, 2.25 GiB; SQLite 3.45.1, the
default 2 MiB page cache; medians of 7 batches of 3,400). *ms per mark* is the whole write of one document, tags + mark.
Page fetches are SQLite's own counters (`sqlite3_db_status` CACHE_HIT + CACHE_MISS), a count that carries to the node.

| layout, OS cache | ms/mark before → after | page fetches/mark | pager misses/mark |
|---|---|---|---|
| pending after the done prefix, warm | 0.0120 → **0.0093** | 21.45 → **17.59** | 0.55 → 0.36 |
| the same, evicted before each batch | 0.0288 → **0.0227** | 21.44 → **17.58** | 0.47 → 0.36 |
| 1 row in 5 pending across the table, warm | 0.0145 → **0.0118** | 21.45 → **17.45** | 1.14 → 1.11 |
| the same, evicted | 0.0374 → **0.0324** | 21.44 → **17.45** | 1.13 → 1.11 |

- The ~4 fetches saved are the uid index's descent. The SQLite COMMIT (38–74 ms a batch) does not move. A 64 MiB cache
  for the transaction removed the spills (1,169 → 0 pages) but moved the WAL volume 1 %: not adopted.
- This VM's marks cost ~1/60 of the node's 0.75 ms, so the node's per-page cost is elsewhere (its storage, its WAL);
  the counts are what transfer, not the milliseconds.

**Batch wall, synthetic, measured here**: the real `stage_fts` of main (1f83b70) and of this branch on the same
manifest, real SQLite and tantivy, the pool modelled as a GIL-free wait of 1.04 ms a document (München's 52.4 % of a
3,392-document batch), `want` pinned at the sizer's ceiling (4,000) as on the node; two runs each, alternated, 8 timed
batches after 2.

| | median batch wall | documents / chunks a batch | docs/s | documents parsed for 30,780 written |
|---|---|---|---|---|
| main | 4.642 / 4.601 s | 3,078 / 20,007 | 664 / 667 | 40,000 |
| **this branch** | **3.328 / 3.324 s** | 3,078 / 20,007 | **926 / 926** | 31,702 (the last batch, parsed ahead) |

- The branch's batch is now the pool's time for its own documents (3,078 × 1.04 ms = 3.2 s): the writes are hidden.
  Here the carry is the larger half (main re-parsed the 922 rows past the cap each batch, 0.96 s); the writes this VM
  hides are ~0.4 s. On the node the writes are ~3 s a batch, so there the overlap is the larger half.
- *Modelled* for the node, not measured: ~3.0 s of pool for 3,392 documents against ~2.6–3.1 s of writes → ~3.1–3.3 s a
  batch, ~1,000–1,100 docs/s. If the writes are then the longer of the two, the next lever is the marks' own cost on
  the node's storage (its WAL, its cache), read from the AFTER profile.

**AFTER (München, to fill on the node).** Same commands as BEFORE: wall docs/s, chunks/s, chunks/doc, `unit costs`
ms/doc, the "parse pool" line, and py-spy on pipeline-wikipedia (the share waiting in `_fts_take_ahead` on the
look-ahead, and in `_mark_indexed_many` / `write_tags_many`); the fts lines now end "parsed ahead" when a batch was.

| | fts docs/s (wall) | chunks/s | chunks/doc | fts ms/doc (`unit costs`) | py-spy: waiting on pool / marks / tags |
|---|---|---|---|---|---|
| BEFORE (live, 2026-11-07) | ~503 | — | 5.9 (batch medians) | — | 52.4 % / 37.6 % / 7.0 % |
| AFTER A, `FTS_OVERLAP=0` (cda6e126, 02:14–02:31) | 511.8 | 2,833 | 5.54 | 8.5 | 44.7 % / — / — |
| AFTER B, `FTS_OVERLAP=1` (restart only, 02:39–02:59) | 481.6 | 2,690 | 5.58 | 1.4 | 53.6 % / — / — |

**AFTER (2026-11-07, the node).** Same profile (night, 12 cores), same mode. Wikidata embedding ran beside both
windows, and gutenberg fts had work in both (123.9 and 93.6 ms/doc). Neither window gives a gain at wall:
512 and 482 docs/s against ~503.
- The marks and tags are GONE from the profile: `_mark_indexed_many` and `write_tags_many` are under 1 % in both,
  against 37.6 % + 7.0 % before. The statement change works as designed.
- The time they freed did not become throughput. In A it went to other work on the same thread: 21.7 % in
  `model_load.ensure_loaded` → `embeddings._warm_first` (an HTTP warm-up of an encoder, waited on in the pipeline
  thread), and 17.7 % in genesis's `import_shard` → `_read_corpus_embedded_shard` (reading an archive shard's
  Parquet). In B the pool wait grew instead (53.6 %), and the parse pool was only 5.8–6.5 of 11 slots in flight.
- So the limit now is what the pool is fed, not the writes. The pool is half idle while the one pipeline thread
  waits on it, then does the next stage's work. The overlap (B) did not fill it: 53 % in flight against 59 %.
- `unit costs` (8.5 vs 1.4 ms/doc) is a 10-minute window's mean and moves with what the window caught. The wall
  rate over 17–19 min is the number here.
- Next: take the encoder warm-up and the genesis read off the pipeline thread (A's 39 %), and find why a batch
  keeps only ~6 of 11 slots in flight. py-spy A: /root/measure/spy-A-overlap0.raw, B: spy-B-overlap1.raw.

## 2026-11-07 — wikipedia fts: the pool fed across batches and by rdf's commits; the archive pass's load and read off the thread — BEFORE (deploy pending)

**Scenario (BEFORE).** The #346 AFTER above: B (`FTS_OVERLAP=1`, live) 481.6 docs/s, the pool 5.8 of 11 slots in
flight, the pipeline thread waiting on it 53.6 %; A 511.8 docs/s with 21.7 % in an encoder warm-up and 17.7 % in a
genesis Parquet read on the same thread. wikipedia: 11.13 M documents still to extract (rdf), so rdf and fts
interleave on its thread (`_next_book`: fts takes the turn once `want` = 4,000 are pending, rdf otherwise).

**Why the pool is half idle (found on a synthetic run, below).**
1. *The tail.* The next batch went to the pool only once ALL of this batch's results were back (`Ahead` was
   started after `_fts_take_ahead`), so nothing was queued behind a batch's last parts: the children that finished
   early idled until the round came back.
2. *The interleave, the larger term.* When a batch ends, the rows the next one needs do not exist yet: rdf makes
   them pending later, a batch at a time. The look-ahead then held only the carry past the chunk cap; the next fts
   round wrote that carry as a batch of its own (an extra tantivy commit) and only then started the full batch's
   parse, which the round after waited for, hidden behind nothing but the carry's own small writes. Synthetic:
   **10 of 20 fts batches were the carry alone**.
3. *What no fts change fills.* While the thread does its own work — rdf's selection and writes, fts's index commit
   and marks, the rest of the round — nothing parseable exists. With rdf batches as large as fts's (4,000), this
   is all that is left (case C below).
4. *Inline on the thread, A's 39 %:* the archive pass (`_drain_remote_archive` > `drain_next_shard` >
   `import_shard`) waited the encoder's LOAD inside its same-function proof (`prove` > `_sample_re_encode` >
   `embed_chunks` > `_warm_first`; `embed = "off"`, so the encoder is unloaded between passes), and decoded its
   shard's vectors as Python floats (`to_pylist`, a million per 1,024 vectors) after reading each row group inline.
   Not the embed stage: the archive pass, on the thread its text stages share.

**The changes, one commit each, deployable alone.**
1. `8e7bf75` — the look-ahead is a `lookahead.Chain` of `Ahead` links (each a `parallel.compute` on a daemon thread,
   unchanged: PARSE_TIMEOUT_S, the in-process fall-back, the profile cap), held up to two batches of rows: a batch's
   carry and the rows after the cursor, and the rows each rdf commit makes pending, added in the commit's step
   (`_fts_after_rdf`). A round takes whole links within one bound, cuts at the chunk cap and its size, puts back
   what it does not write. Selection, order and what is indexed unchanged; each batch's commit, then its marks.
2. `d604f24` — the pass asks `embeddings.warm_behind` before it starts: a cold model loads on a daemon thread
   (`model_load.warm_behind`, `ensure_loaded`'s own flight and bound), the drain returns, rdf/fts run, and the pass
   starts once the model is loaded. A load that ends without the model lets the next pass go (BEHIND_GRACE_S, 60 s).
3. `bac309c` — the shard's vectors from the column's values in one numpy conversion (byte-identical, tested per
   list type), and the next row group read and decoded on a daemon thread, two batches ahead, bounded.

**Synthetic, measured here** (4 vCPU VM; the real `stage_fts`/`stage_rdf` rounds, SQLite and tantivy, a real pool of
11 spawned children; each document's parse SLEEPS a modelled cost in its child — lognormal chunks, mean 5.6, 3 ms +
1.5 ms a chunk — and metadata 1 ms; 40,000 documents; each fts batch also waits 1.5 s GIL-free, the node's other
thread work, so main's interleaved case reads ~64 % busy as the node's 53–59 %. *Children busy* integrates the
children's own per-row spans; *in flight* is `parallel.occupancy()`, the "parse pool" line. main 12e0ee8 against
the chain, both `FTS_OVERLAP=1`, alternated, two runs each. The harness is not in the tree: the parse is replaced in
the children by importing a module that patches `parallel._one`, which no tool of the node should do.)

| case | docs/s main → chain | children busy (of 11) | in flight | fts batches (carry alone) | 0.5 s bins < half busy |
|---|---|---|---|---|---|
| A. fts alone | 809 / 811 → **855 / 856** | 9.36 → **9.89** | 9.68 → 10.0 | 12 (0) → 12 (0) | 13.1 % → 9.6 % |
| B. rdf 1,000 a batch | 548 / 547 → **582 / 582** | 6.93 → **7.37** | 7.15 → 7.62 | 20 (10) → **12 (0)** | 33 % → 29 % |
| C. rdf 4,000 a batch | 551 / 553 → 552 / 549 | 6.98 → 6.97 | 7.18 → 7.16 | 20 (10) → **12 (0)** | 34 % → 34 % |

- A: the tail filled (+5.6 %). B: the carry no longer a batch of its own, the parse run during the rdf rounds
  (fts batch median 4.75 → 3.03 s; +6.3 %). C: rdf makes the whole next batch pending in one commit and fts takes it
  at once, so its parse is waited for in full either way; the pool idles only while the thread does its own work
  (p10 of the busy children per 0.5 s: 0.0 in B and C, both sides). Which case the node is in is the length of its
  rdf lines ("extracted N documents in one transaction"): `RDF_BATCH_DOCS` is sized up to 4,000 like fts.
- The archive pass's read (`readbench.py`: 60,000 1,024-dim vectors, row groups of 10,000, best of 3): alone
  4.469 → **0.542 s** (float32; reader CPU 3.851 → 0.042 s), 4.603 → 0.768 s (float64); with 0.5 ms of GIL-free work a
  document, 10.94 → **6.30 s**, the read hidden behind the work.
- The warm: three drains with a 10 s load in flight return in under 2 s, nothing imported, one warm sent (test).
- Residual and next lever, not done: in case C the pool waits for the thread's own work. Filling it needs rdf's
  next batch (selection and metadata) in the pool while fts writes — an rdf look-ahead — or the index adds streamed
  as parts answer; both change what runs when, and are for their own measurement.

**Deploy order (§6.8), each measured alone.** (1) `8e7bf75` first: every minute of wikipedia's fts sees it; 20 min,
the same commands as #346's AFTER plus the count of fts lines that are the carry alone (a batch well under the
median right after a full one) and the "parse pool" line. (2) `d604f24` next, over a window that holds an archive
pass (they came every 1–2 h): py-spy on the pipeline thread — `ensure_loaded` / `_warm_first` must be gone from it —
and the line "the encoder is loading for the same-function proof". (3) `bac309c` last, over the next pass:
`_read_corpus_embedded_shard` / `to_pylist` / `read_row_group` gone from the pipeline thread, and the pass's own
duration. (2) and (3) show in different frames of the same profile, so if passes are rare (3) may follow (2) as soon
as (2)'s first pass is read.

**AFTER (München, to fill on the node).**

| | fts docs/s (wall) | chunks/s | chunks/doc | fts batches (carry alone) | parse pool in flight | py-spy: pool wait / warm / genesis read |
|---|---|---|---|---|---|---|
| BEFORE B (cda6e126, `FTS_OVERLAP=1`) | 481.6 | 2,690 | 5.58 | — | 5.8 of 11 | 53.6 % / — / — |
| BEFORE A (cda6e126, `FTS_OVERLAP=0`) | 511.8 | 2,833 | 5.54 | — | 6.5 of 11 | 44.7 % / 21.7 % / 17.7 % |
| AFTER (1)+(2)+(3) together, A `FTS_OVERLAP=0` (6afbe35, 12:02–12:21) | 173.4 | 1,613 | 9.30 | — | 3.1 of 11 | — / — / 15.2 % `_read_behind` (queue wait) |
| AFTER (1)+(2)+(3) together, B `FTS_OVERLAP=1` (6afbe35, restart only, 12:26–12:46) | 257.6 | 1,609 | 6.24 | — | 3.5 of 11 | — / — / 8.8 % `_read_behind` (queue wait) |

**AFTER (2026-11-07, the node, 6afbe35).** (1), (2) and (3) reached the node in ONE deploy (7364b7b, then 6afbe35),
not one at a time as planned, so their effects are not separable here. The A/B is FTS_OVERLAP alone: 20 min each, 3 min
warm-up, the day profile (12 cores), wikidata's Nemotron embedding beside both
(/root/measure/overlap-ab2.txt, /root/measure/spy2-{A-overlap0,B-overlap1}.raw).
- **Per chunk, no difference:** 1,613 against 1,609 chunks/s. The docs/s differ only with chunks/doc (9.30 French
  genesis documents in A, 6.24 in B). FTS_OVERLAP=1 stays live, the code's default (architecture session).
- **Not like for like otherwise:** in B gutenberg's discovery ended (38 changed books; rdf 9.3 ms/doc) and genesis
  logged 164 import lines, against 0 in A; during A a read-only scan of wikidata's manifest ran (86 s, ionice idle).
- **The thread, py-spy 60 s:** no `ensure_loaded` / `_warm_first` frame in either (2); the genesis Parquet read is
  off the thread, which waits on its queue (`_read_behind`, 15.2 % / 8.8 %) (3). What remains on the one pipeline
  thread: `unchanged_books` 13.7 % / 9.1 %, `chunks_for_rows` 12.5 % / 8.4 %, the encoder post 10.4 % / 7.7 %,
  `fts_for_rows` 8.8 %, and in B `_rdf_one` 31.5 % (gutenberg's 38 plus wikipedia's).
- **The bound:** the pool is 28–32 % in flight both ways, so wikipedia waits on genesis's import and the shared
  pipeline thread, not on the overlap. The next lever (multi-core audit) is taken from these profiles.

## 2026-11-07 — retired backends removed (deploy/vega/retired_backends.py, main 087e37a) — DONE

On the operator's yes ("Delete all listed"), `--delete` on LocalAI's backends path and on each
`/mnt/ssd5/apps/localai/backends-bak-*`; the `live` and `named by` lines are left out here
(/root/measure/retired-backends-delete-20261107.txt has them).

```
### backends path
codexes: 6 read under /mnt/ssd4/apps/louise-rag/data/collections and /mnt/tank/apps/louise-shard; archives in /mnt/tank/apps/louise-platform-images/backends
removed  louise-cpu-llama-cpp-16acc89  81,429,504 B (0.08 GB)
removed  louise-sycl-f16-llama-cpp-16acc89  470,458,880 B (0.47 GB)
removed 2 of 2: 551,888,384 B (0.55 GB) counted; free space on /mnt/ssd5/apps/localai/backends 118.44 -> 118.44 GB (+0.00 GB)
### /mnt/ssd5/apps/localai/backends-bak-20261027
refused  louise-sycl-f16-llama-cpp: named by the Codex of gutenberg, pubmed, wikidata-bge-retired, wikipedia, and /mnt/tank/apps/louise-platform-images/backends/337ef98b4503cf75baa188a60b10fc7ac2a562a8560d08dee7aff21f85fc596b.tar.zst unpacks to nothing (NoZstd: no zstd here: neither the zstandard module, pyarrow, nor the zstd program), not sha256:337ef98b…  (09 §9.3)
removed 0 of 1: 0 B (0.00 GB) counted
### /mnt/ssd5/apps/localai/backends-bak-20261030-110
removed  vega-llama-cpp-cpu  259,072 B (0.00 GB)
### /mnt/ssd5/apps/localai/backends-bak-20261031-116
removed  models  59,392 B (0.00 GB)
removed  vega-llama-cpp-cpu  263,168 B (0.00 GB)
removed  vega-louise-python-20261030  259,072 B (0.00 GB)
### /mnt/ssd5/apps/localai/backends-bak-241
removed  vega-llama-cpp-cpu  209,917,440 B (0.21 GB)
removed  vega-llama-cpp-up  210,015,744 B (0.21 GB)
removed  vega-louise-python-20261030  217,892,352 B (0.22 GB)
### /mnt/ssd5/apps/localai/backends-bak-cutover-20261102
removed  models  128,000 B (0.00 GB)
removed  vega-llama-cpp-cpu  209,974,784 B (0.21 GB)
### /mnt/ssd5/apps/localai/backends-bak-wrapper-rename-20261103
removed  models  87,040 B (0.00 GB)
freed (live data): backends dataset 526 MiB, localai dataset 803 MiB; the free space returns as ssd5's 1-week snapshots expire
```

- The refusal is the host's missing zstd, not the archive: 337ef98b… verified in the worker image the same morning.
  #363 (`.verified` sidecars) lets the host accept it; that tree stays until then.
- Earlier the same day, by hand on the operator's yes: backends-retired-20261102 (3.4 GB) and five Python engines
  with their wrappers (~20.5 GB). One of them, louise-python, was pubmed's document engine (9eb8807c…); it was
  recovered from the 01:00 snapshot into the archive and verified. That is why the tool now refuses a Codex-named
  engine without a verified archive.

## 2026-11-07 — a reranked list holds one claim, from its warm to its last variant — MEASURED

**Scenario (BEFORE, München, 2026-11-07).** Searches beside wikidata's Nemotron embedding (on the card, ~2 s a
request, 4 in flight), against searches with no corpus embedding. `timings.rerank` of the live searches:

| | n | median | p95 |
|---|---|---|---|
| with wikidata embedding | 50 | 8,475 ms | 13,762 ms |
| without embedding | 320 | 5,359 ms | 7,913 ms |

The p95 with embedding is over the rerank's 12.8 s bound, so about 1 search in 20 loses its rerank.

**The defect.** `_rerank_list` calls the reranker once per language variant, 9–37 ms apart (2026-10-25's
timing). Each call held the claim alone (`dispatch.call`), so it cleared between two variants. A corpus request
standing aside polls every GATE_POLL_S (0.1 s). One that polled in that gap went out and shared the card with the
next variant. Before the fix, `tests/test_rerank_claim.py` read the claim inactive at the warm, the cut and before
each call, and recorded a clear (`0.0`) between the two variants' calls.

**The change (web; `retrieval._rerank_list`).** One claim per reranked list, at RERANK, from `_warm_reranker`
through the cut (`fit_to_window`'s tokenizer calls) to the last variant's call. Each call's own `dispatch.call`
nests in it. The plan, the legs, the attach and Ask's prompt (gaps (a), (b), (c) of 2026-10-25) are unchanged:
corpus still fills them, as the operator decided that day.

**The idle this adds** is the card idle inside a list that corpus could have filled:
- the spacing between variants: at most 5 × 37 ms = 185 ms a list, for the 6 calls 2026-10-25 measured;
- a 5xx retried once: its 0.25 s pause (0.21 % of calls on 2026-10-28);
- the tokenizer calls, which 2026-10-25 counted in gap (b). They are made only for a candidate over 4,096 bytes at
  the default window of 2,048, so usually there are none.

**Deploy unit.** The web, for the claim (and any `chat_eval` process, which searches in its own process). The
worker, for the stand-aside counter of 46008b7. Its line is `[sched] stood aside for a person's query (since
start) — <collection>: N requests, S s[, D deferred]`.

**AFTER (München, to fill).** The same `timings.rerank` median and p95 with wikidata embedding, and the stand-aside
line over the same window.

| | n | median | p95 | stood aside (wikidata) |
|---|---|---|---|---|
| BEFORE, with embedding | 50 | 8,475 ms | 13,762 ms | — (not counted then) |
| AFTER, with embedding (69eda8b) | 50 | **5,491 ms** | **7,843 ms** (max 8,518) | 235 requests, 928.5 s since 07:10 |
| unloaded, node paused (11-06) | 320 | 5,359 ms | 7,913 ms | — |

AFTER: München, 2026-11-07 08:24:50–08:35:47. The 50 searches of searches-gutenberg-2.jsonl
replayed live, one after another (`louise_search` in the web container), with wikidata embedding;
per-search timings in /data/chat-eval/rerank-claim-69eda8b.jsonl. The rerank is back to the
unloaded level and the p95 is under the 12.8 s bound: no search loses its rerank.

What it cost wikidata, in chunks per ~2-min line: 4,604 / 4,435 / 4,005 / 3,828 / 4,356 before the
replay (~35/s), then 2,013 / 1,565 / 1,395 / 1,497 / 1,506 during it (~12.5/s). That is the worst
case, a search every 13 s without a pause; a person's occasional query costs it only for its own
seconds.

**Gap (b), settled by the AFTER row: no question for the operator.** With the gaps between variants
closed, the rerank is at its unloaded time, so what corpus does in gap (b) costs the reranker
nothing measurable. What follows was the open question before the measurement: The 2026-10-25 trade assumed a corpus request of 0.43 s with 2 in flight
(gutenberg on demand, batch 1). Today wikidata's are ~2 s with 4 in flight. Gap (b) is the dense search, fusion,
attach and tokenize before the first rerank, 0.7–1.1 s. A corpus request sent there now shares the card with the
first rerank call for up to ~2 s, against ~0.43 s then. Whether the claim should cover it is the operator's
question. The AFTER row shows how much of BEFORE's +3.1 s median is left once the gaps between variants are closed.

## 2026-11-07 — the read cache: one byte budget per process, Arrow memory released on eviction — BEFORE (deploy pending)

**Scenario (BEFORE, München, the live node).** The worker was OOM-killed at 03:23 (cgroup 24 GiB) and came back by
itself. 13 pool processes (the worker's 11 parse children and 2 of the scheduled check) and the parent. Each of the
11 children sat at **~1.05 GB RssAnon**. Each process kept FIVE read caches, each with its own byte budget: wikidata
pack 256 MiB, wikipedia archive 256, pubmed pack 64, page_props 64, records frames 64. That is **704 MiB a
process**, ~9.6 GiB over 14 processes. One child serves several collections: wikipedia's rdf/fts reads archive row
groups (~49 MB each, `archive._group_table`), and wikidata's embed stage cuts its short candidates in the pool from
its pack (`EMBED_PREPARE_MAX_CHUNKS` → `parallel.chunks_for_rows`). Both read through the records' frames
(`record_source`). München's probe, one spawned child, wikipedia rows only: RssAnon ≈ 290 MB +
`pa.total_allocated_bytes()`. The latter grows in 49 MB steps (one row group each) and is never released. At 10,000
rows: 436 MB RssAnon, 146 MB pa. The Arrow pool is mimalloc. Throughput: wikipedia fts **~528 docs/s** at
`FTS_BATCH_DOCS=100`; wikidata embed **~18 chunks/s**, bound by the card.

**The change (one deploy).**
1. One `GroupCache` per process (`backend.READ_CACHE`, budget `READ_CACHE_BYTES`, 256 MiB by default). Each reader
   holds a handle on it whose keys carry the reader's name: `forget`, `clear`, `nbytes` and `len` stay the reader's
   own, the least recent unit of any reader goes first, and the unit just read is still always kept.
2. A `put` that evicts calls `pa.default_memory_pool().release_unused()` (`backend.release_arrow_memory`). The call
   is guarded and never imports pyarrow, and a get or a put that evicts nothing does not call it.
3. The beat's `_log_shares` logs `read cache (this process) — …`: bytes, units, evictions, releases, and per reader
   bytes, units, hits and misses since start. This is the parent's cache only. A child's numbers stay in the child
   (a part answers with its rows' results, nothing else), so read the children from `/proc`.

Not changed: `PARTS_PER_CHILD`, the pool size, the fts batching, what is read.

**Measured here, not on the node** (pyarrow 25.0.1, mimalloc; three row groups kept, the oldest dropped per read,
200 reads):

| groups of | RssAnon, no release | RssAnon, release per drop | release call (median) | read median, no release → release |
|---|---|---|---|---|
| ~24 MB | 180–185 MB | 104 MB | 0.24 ms | 9.6–10.1 → 18.8 ms |
| ~0.5 MB | 184–190 MB | 37 MB | 0.035 ms | 0.28–0.31 → 0.59 ms |

- The cache's ceiling goes from 704 to 256 MiB a process, ~9.6 to ~3.5 GiB over the 14 processes.
- The release has a price. Memory handed back must be faulted in again by the next read, which here doubled a read.
  At the node's read rate (a few MB/s of row groups across all children) that is about a millisecond of CPU a
  second. This is an estimate, not a measurement.

**THE RISK.** A child that alternates between collections now shares 256 MiB between them. wikidata's lines can
evict the archive groups wikipedia is about to read again, and the reverse. A re-read is a re-decompression, and
`PARTS_PER_CHILD`'s history is a 4.6× regression that came from re-decompression. The AFTER's like-for-like docs/s
decides. If it falls, or the archive's misses climb in the parent's line, the first lever is `READ_CACHE_BYTES`
(env, a restart, no deploy), before a revert.

**AFTER (München, to fill on the node).**
- Each child's RssAnon after an hour: `grep RssAnon /proc/<pid>/status`.
- The cgroup's `anon`: `grep -w anon /sys/fs/cgroup/memory.stat`.
- wikipedia fts docs/s at `FTS_BATCH_DOCS=100`, like for like (chunks/doc beside it).
- wikidata embed chunks/s.
- The worker's `read cache (this process)` line.

| | child RssAnon (1 h) | cgroup anon | wikipedia fts docs/s (chunks/doc) | wikidata embed chunks/s | OOM kills |
|---|---|---|---|---|---|
| BEFORE (live, 2026-11-07) | ~1.05 GB × 11 | — | ~528 | ~18 | 1 (03:23) |
| AFTER | | | | | |

## 2026-11-07 — the scheduled check: a crash-loop bound, admission by memory, its output to files — BEFORE (deploy pending)

**Scenario (BEFORE, München, the live node).** The worker container's cgroup is 24 GiB. In it: the worker's main at
**7.1 GB**, its 11 parse children at **~0.87 GB** each (~9.6 GB), and wikidata's scheduled check (75.9 M records),
`louise hold check wikidata` as a child in its own session, at **~6.4 GB**: its main ~4.8 GB and 2 pool children at
~0.78 GB each (`CHECK_SHARE` = 4). The sum passed the cap. The kernel killed the worker at **06:17**, with the check
running. `turn` recorded nothing for a run that ended "stopped", by design ("it runs again at the next start"), and
it recorded nothing for a run its worker died under. The worker came back by itself, and at **06:18:01** it began the
same check from zero. Check → OOM kill → restart → check: it never completes, and each round costs the whole node a
restart.

**The change (one deploy, `app/node/scheduled_checks.py`).**
1. **A crash-loop bound** (systemd's StartLimitBurst within StartLimitIntervalSec; Kubernetes' CrashLoopBackOff).
   Before a run, `state/scheduled-check.started.json` is written atomically: the snapshot id and hash, the time, the
   pid and a run id. The run removes it when it ends, and removes it at a stop as soon as the run sees the stop, before
   the child is ended. The worker joins the check thread at exit (`CHECK_STOP_WAIT_S` = 35 s, inside the 120 s
   grace). If a turn finds a marker, the worker died under that run. The turn records it `interrupted`, counted per
   snapshot. After `CHECK_MAX_INTERRUPTS` = 2, `due` is False until a cadence after the last start, or until a new
   snapshot. `hold collection show` says "interrupted 2 times: … retried at <UTC>, or sooner for a new snapshot".
2. **Admission by memory.** A check starts only if the cgroup has room for it. Room is `memory.max` less the working
   set: `memory.current` − `memory.stat` `inactive_file`, the figure kubelet evicts on. Page cache alone would block
   every check. The check needs its last peak × 1.2, or **4 GiB** when no peak is known. That default is gutenberg's
   2.6 GB, the largest check measured to its end (2026-10-08), × 1.2 = 3.1 GB, rounded up. If no limit can be read,
   the check is admitted, as before. A check with no room is deferred, never failed, with one line at most every
   10 min that names the collection and the numbers. The peak is the sum of VmRSS over the check's session, sampled
   each second in `run_one`'s loop (0.57 ms a sample at 76 processes, measured in the dev container). It is written
   into the marker as it grows, so a run the kernel kills leaves its peak, and the next start asks for it.
3. **stdout and stderr go to files, not pipes.** With `communicate()` only at the end, a check that wrote more than
   64 KiB to stderr blocked for ever. Measured in the dev container with 1 MiB of stderr: the old runner gave "timed
   out" at its 5 s timeout, the new one passed in 1 s. stderr is kept whole in `state/scheduled-check.stderr`, with
   its last lines in the record. The report goes to an unnamed file in the state directory, on /data. A tmpfs there
   would be charged to the cgroup.

Not changed: the cadence, `CHECK_SHARE`, the timeout, what a check runs.

**What to expect.** wikidata's next start after the deploy has no record, so it needs the 4 GiB default, and it is
admitted. Its peak (~6.4 GB) lands in the marker. If the kernel kills the worker again, the next start records
interruption 1 and needs 6.4 × 1.2 ≈ 7.7 GB free in the cgroup's own working set. That is not the RSS sums above,
which count shared pages more than once. A second kill holds the check back for a month. Admission alone does not
promise there is no OOM: the parse pool can grow after the check starts. The bound is what ends the loop. If the
check never finds the room, it stays deferred and says so every 10 min. That is the honest outcome: this check does
not fit beside the parse pool, and the operator decides.

**AFTER (München, to fill on the node).**
- `louise hold collection show wikidata`: the `scheduled_check` block (outcome, `peak_rss`, `interrupts`, `note`).
- The worker log's `[node info:check]` lines: admitted or deferred, with the numbers.
- OOM kills with a check running (`dmesg`, the container's restart count).
- The cgroup's working set while the check runs: `memory.current` and `inactive_file` from `/sys/fs/cgroup/`.

| | check peak | worker main + parse children | OOM kills with a check running | check restarts from zero |
|---|---|---|---|---|
| BEFORE (live, 2026-11-07) | ~6.4 GB (4.8 + 2 × 0.78) | 7.1 + 11 × ~0.87 GB | 1 (06:17) | 06:18:01, unbounded |
| AFTER | | | | |

## 2026-11-07 — the worker's glibc arenas capped at 2 (MALLOC_ARENA_MAX) — MEASURED

**The defect.** The worker's main was OOM-killed at 06:17 at 7.1 GB, growing
~1 GB an hour from 2.4 GB at a start. It was not the read cache, which held
3.4 MiB in main, and not genesis's demand, which had 25,222 candidates in all.
smaps at 06:35 (München): 2,940 MB in 47 glibc 64-MiB arenas and 1,548 MB in
mimalloc's ≥ 1 GiB regions. py-spy: 102 threads, 65 of them an idle
ThreadPoolExecutor, most likely wikidata's embed window (64 documents
submitted at once). Each thread that allocates gets its own arena, up to
8 per core, and keeps what it frees.

**The change.** glibc's own control, `MALLOC_ARENA_MAX=2` (mallopt
M_ARENA_MAX), in the worker's environment: deploy/truenas-app.yaml, applied
live by deploy/16f/set_mem_limits.py. The parse children inherit it.

| 06:39–07:39 (München) | before the cap | with the cap |
|---|---|---|
| main RssAnon | 5.5 → 6.5 → 7.1 GB, killed | 1.6–3.8 GB, every 5 min, bounded |
| glibc arenas | 47, 2,940 MB | 5 → 9, 318 → 573 MB |
| mimalloc ≥ 1 GiB regions | 1,548 MB | 49 → 67 MB |
| OOM kills | 1 in the hour | 0 |
| wikidata embed | ~18 chunks/s | 34.4 chunks/s |
| fts | (genesis-mixed, not like for like) | 1,161 chunks/s (French, 8.48 chunks/doc) |

The cap costs nothing measurable on either rate. The children's ~1 GB each is
NOT arenas: 3 sampled at 969/953/1010 MB at the start, 911/859/813 at the end
(respawned). That stays open.

## 2026-11-08 — the resident set preloaded within a measured budget (app/engines/resident.py) — BEFORE (deploy pending)

**Scenario (BEFORE, München, 03:25).** Every collection on on-demand, so every encoder in the resident set: 11
models, 28.3–28.5 GB resident on the 32.7 GB B70. Each preload passed the room check ("needs 1,113 MiB, 8,572 MiB
free under the 0.95 line"). The compute buffers then took the card past LocalAI's reclaimer line (0.95 ≈ 31.0 GB):
"evicting LRU backend usage_percent=95.9/95.3/95.2", evicting vega-medcpt-query, silero, omnivoice and the chat
model while not busy. One question paid two chat cold starts of 11–15 s; the keeper's back-off then held the chat
off for 10 min. Usage: 3 questions in 24 h, all probes; MADLAD only in warm-up.

**The change.** What is preloaded is fitted to threshold × total − the working margin − an eviction penalty, the set
counted at rest (each model's fewest `size_vram` bytes seen). The margin is the growth: the peak over 6 h of the
card's count minus the at-rest sizes of what LocalAI lists loaded; 3.0 GiB before any sample (31.36 GB read −
28.4 GB at rest). The penalty: each reclaimer eviction of a preloaded model adds its at-rest size, halved after
each 2 h without another (AIMD). All in `state/resident-budget.json`. Filled by priority: chat, rerankers, speech;
query encoders; document encoders; MADLAD; recency within a tier; the loads in that order. The rest loads on
demand. Nothing unloaded; the room check and back-off unchanged. Expected on that night's set: MADLAD out, the
other 10 in.

**AFTER (to fill on the node).** `louise node resident show`: the margin measured, the penalty, the budget, which
models are out.
Reclaimer "evicting LRU backend" lines per hour; the keeper's back-offs; first-question latency after ≥ 5 min idle.

| | models preloaded | card peak | reclaimer evictions | chat cold starts on a question |
|---|---|---|---|---|
| BEFORE (live, 2026-11-08 03:25) | 11 of 11 | 95.9 % | 4 models, idle | 2 (11–15 s) |
| AFTER | | | | |

## 2026-11-08 — the vector index refresh capped at 500k unindexed rows, and a quiet table folded in (app/store/vector_index.py `refresh_due`, `_quiet`) — deployed 9bb6714, measured

**Scenario (BEFORE, München, vec_latency.py, 36 runs, node paused, warm pass first, the 10-31 script).** Wikipedia is
embedding. `index_stats`: 147,662,989 rows. vector_idx IVF_PQ has 146,226,722 indexed and 1,436,267 unindexed, in 2
indices. lang_idx is the same; book_id_idx has 13,581 unindexed. The refresh fires at max(50k, 2 % × rows) = 2.95 M,
so it was half-way there. The same latency on three images, so #415's caches are not the cause:

| image | unfiltered median / p90 | lang=en median / p90 |
|---|---|---|
| 4f521da (before #415) | 1,153 / 1,257 ms | 1,580 / 1,677 ms |
| cbab692 | 1,028 / 1,095 ms | 1,490 / 1,626 ms |
| 1fd3914 | 1,095 / 1,183 ms | 1,488 / 1,676 ms |
| 2026-10-31, indexed (#68) | 57 ms | 202 ms |

Every query flat-scans the unindexed rows: (1,095 − 57) / 1,436,267 ≈ 0.72 ms per 1k rows.

**The change.** The refresh is due at max(50k, min(2 % × rows, 500k)). The 2 % was set for the whole-table
`optimize()` (41 min on wikivec, HDD). Since 2026-10-23 a refresh is a delta that costs with its new rows alone
(normattiva: 93.1 s for 591,591 rows, against 404.9 s folded into the base). So the fraction only delays it on a big
table. Expected on wikipedia: at most ~0.4 s just before a refresh, and a delta of ~80 s every few hours of embedding.
Tables under 25 M rows are unchanged.
And the idle path (scheduling.md §6, 6): a table whose unindexed count has not moved for a whole pass (30 min) folds
in whatever reaches the 50k floor. Otherwise a collection that finishes under its threshold is scanned for good.

**AFTER (München, 9bb6714, deployed 16:07Z).** The worker's first index pass, verbatim:

    17:08:07 [wikipedia info:index] vector index refresh started: 1436267 unindexed rows of 147662989, 296 fragment(s); this collection's maintenance waits until it ends
    17:10:09 [wikipedia info:index] vector index refreshed: 1436267 unindexed rows folded in (122s); 0 remain; 3 index(es)

`index_stats` right after: vector_idx IVF_PQ 147,662,989 indexed, 0 unindexed, 3 indices; lang_idx (3 indices) and
book_id_idx (5) also 0 unindexed. Then vec_latency.py, the same 36 runs, node paused 16:10:13–16:10:34Z, warm pass
first, the web's image:

| | unindexed rows | refresh time | unfiltered median / p90 | lang=en median / p90 |
|---|---|---|---|---|
| BEFORE (1fd3914) | 1,436,267 | (not due) | 1,095 / 1,183 ms | 1,488 / 1,676 ms |
| AFTER (9bb6714) | 0 | 122 s (expected ~80 s) | 155.4 / 169.9 ms (max 218.0) | 86.0 / 98.5 ms (max 108.2) |

**Reading.** The delta cost 122 s for 1.44 M rows, about 85 µs a row (normattiva's 93.1 s for 591,591 was 157 µs).
The filtered search is now faster than on 10-31 (86 against 202 ms). The unfiltered one is not back to 57 ms: it is
155 ms with 3 vector indices, against 2 on 10-31. Whether the third index costs that, or the row mask's absence changes
the plan, is not measured here; the next merge of the deltas (`VECTOR_INDEX_MAX_INDICES` = 4) would tell. Worker
restarts over the pass: 0. Files: /root/measure/refresh-9bb6714.txt, lat-9bb6714.txt.

## 2026-11-09 — the text index's look-ahead holds the pool's window, and its batch line splits its time (app/node/worker.py `_fts_ahead_rows`) — BEFORE (deploy pending)

**SCENARIO (BEFORE, München, from the worker log, 2026-11-08 23:51 → 11-09 03:45Z).** normattiva-nemo's text-index
stage, the whole collection: 341,959 documents, 7,931,687 chunks, 0 errors, 13,310 s of fts stage time, ~26 docs/s and
~593 chunks/s. Running beside it: wikidata's embedding and other collections' passes sharing the 11-child parse pool.
The stage ran continuously (~1,100–1,200 s of stage time per 20-min bucket); every one of its 344 interval lines says
"parsed ahead". Pool occupancy over 10-min windows: 4.2–9.4 of 11 slots in flight, shared.

| 20-min bucket | docs | chunks | stage s | docs/s | chunks/s | chunks/doc |
|---|---|---|---|---|---|---|
| 00:40 | 102,418 | 520,982 | 488 | 209.7 | 1,067 | 5.1 |
| 01:20 | 23,413 | 1,307,067 | 1,137 | 20.6 | 1,150 | 55.8 |
| 02:20 | 2,355 | 325,757 | 1,094 | 2.2 | 298 | 138.3 |
| 02:40 | 1,969 | 282,305 | 1,152 | 1.7 | 245 | 143.4 |
| 03:20 | 1,809 | 248,981 | 1,137 | 1.6 | 219 | 137.6 |
| 04:00 | 981 | 181,792 | 521 | 1.9 | 349 | 185.3 |

In the slow hours the batches held 1–2 documents: "indexed 2 documents / 444 chunks in one commit (25.2s, parsed
ahead); since the last line: 33 batches, 34 documents, 3476 chunks in 114.0s".

**Reading.** The sizer sizes the batch by DOCUMENT (app/node/sizing.py), and a long document costs seconds, so it took 1–2.
The look-ahead held two batches' rows (`_FTS_AHEAD_BATCHES * want`), so 2–4 documents were parsed ahead, ~2 of the
pool's 11 children. The wait for those parses counted in the batch's time, which kept the next batch as small. Whether
the commit (München's reading: 1.6–25 s per commit on the single writer) or the parse wait dominated cannot be read
from the total: the line did not split it.

**The change.** (1) The look-ahead holds at least the pool's window, `PARSE_PROCESSES × IN_FLIGHT_PER_CHILD` rows
(22 on the node), one link each however small the batch. A batch of hundreds of documents (wikipedia) is unchanged.
(2) The batch line splits its time: "(25.2s: parse 22.1, index 2.6, the rest 0.5, parsed ahead)". The summary adds
"N s of it parsing". Expected on a long-document pass: the pool's share for it near its slots, the parse share of
the batch time falling, and the sizer's batch growing by itself. If the index share stays the larger, the commit is
the bound, and a batch sized by chunks is the next change.

**AFTER.** Owed: the next long-document fts pass (the FR/DE/EU collections, or a `dev reindex` sample of
normattiva-nemo), with the split lines and pool occupancy.

## 2026-11-09 — a person's question holds the card whole, and the corpus pins go meanwhile (operator, choice B; app/rage/dispatch.py `question`, app/engines/model_pins.py `release_for_question`) — BEFORE (deploy pending)

**SCENARIO (BEFORE, München, deploys 3c0ba7c #441 and 8b26a9c #442, node running).** wikidata embedding (Nemotron,
pinned), normattiva-nemo and others idle or indexing; one Italian Ask on gutenberg per deploy, through the tunnel.
The card at the Ask: MADLAD 8.0, chat 6.1, Nemotron 4.4 (pinned for wikidata), omnivoice 2.2, dar-legal-it 1.8,
bge-m3 1.3, rerank-bge 1.0 GB and the smaller ones; qwen3-4b (gutenberg's query encoder, ~5.6 GB) does not fit beside
them.

| deploy | LocalAI during one Ask | cold loads | search / answer |
|---|---|---|---|
| 3c0ba7c | evict chat → load chat → evict qwen3-4b → load qwen3-4b → evict chat → load chat → evict qwen3-4b | qwen3-4b 8.0 + 7.2 s, chat 8.7 + 6.5 s | 38.9 s / 18.5 s, then 70.0 s / 19.9 s |
| 8b26a9c | load MADLAD → evict chat → load chat → evict MADLAD | MADLAD 9.9 s, chat 12.3 s | 55.4 s / 22.5 s (first word 13.9 s) |

**Reading.** The claim was held per model call: between a question's steps it fell, the corpus came back, and the
corpus encoders — pinned while they process (operator, 2026-10-23), and the most recently used — were never the
reclaimer's choice: the question's own models were, in turn.

**The change.** (1) A relay job (search, answer) holds the node's claim from its first step to 15 s after its last
(`QUESTION_LINGER_S`, the gap before the page asks for the answer). (2) The first corpus request that stands aside
releases the worker's pins (`worker …` holders; a gate's or pass's are kept), and a corpus batch starting during the
question does not pin. Its encoders, unused since the question began, are then the least recently used. The corpus
pins again at its next batch after the question, and reloads an encoder the reclaimer took (the operator accepted
~5–15 s of indexing per question).

**AFTER (München, 338ba39, the operator's own Asks 10:38–10:56Z).** The release works, verbatim: "model pin: a
person's question holds the card; corpus pins released until it ends: vega-nemotron-3-embed-1b". The reloads remain:
search 15.3 / 33.5 / 39.7 / 17.9 s, chat cold 15.2 / 5.5 / 5.9 s, MADLAD cold 10.4 / 8.3 s. Mid-question ~25.6 GB
resident without chat; chat's load evicted MADLAD, its true LRU (last used 5 min before): the query encoders and
Nemotron were used later. Not this change's defect: the card cannot hold the question's set beside them. Superseded
by the operator's corrected workflow ([ask-card-workflow.md](ask-card-workflow.md)): corpus encoders unloaded
actively for a question.

## 2026-11-12 — the text index's batch sized in CHUNKS, not documents (app/node/worker.py `fts_sizes`) — BEFORE (deploy pending)

**The change.** The sizer's affine fit for the index stage is now `fixed + per chunk`; it was `fixed + per
document`. The batch is cut at the chunk budget it gives. The document count, which bounds the look-ahead, is
that budget over the MEDIAN chunks per document of the last 256 documents. Unmeasured collections start at
FTS_BATCH_DOCS, as before.

**BEFORE** (München, from normattiva-nemo's manifest `events`, 359 fts lines, 2026-11-08T23:51Z → 11-11T19:26Z;
the file is /mnt/ssd3/louise-build/measure-nemo-fts-lines.txt):
- **Totals:** 4,306 batches, 341,575 documents, 7,916,718 chunks (23.2 chunks/doc), 13,325 s of stage time;
  594 chunks/s, 3.09 s a batch.
- **Per commit:** single commits under 200 chunks take a median 2.0 s; those of 2,000 chunks or more take
  9.8 s. That is about 2 s a commit plus about 4 ms a chunk.
- **By batch size:**

  | docs/batch | batches | chunks | stage s | share | chunks/s |
  |---|---|---|---|---|---|
  | ≤ 1.5 | 572 | 81,506 | 1,705 | 12.8 % | 48 |
  | 1.5–5 | 621 | 269,392 | 1,443 | 10.8 % | 187 |
  | 5–50 | 1,950 | 3,189,375 | 6,001 | 45.0 % | 531 |
  | > 50 | 1,163 | 4,376,445 | 4,175 | 31.3 % | 1,048 |

- **Cause:** a few very long documents made the per-document rate huge, so the batch fell to 1–5 documents.
  Those batches spent 24 % of the stage on 4.4 % of the chunks.
- **Expected:** those chunks at ~1,000 chunks/s take about 350 s instead of 3,148 s, a saving of about 2,800 s
  (21 %). The cost test, tests/test_sizing.py, gives a budget of 2,500 chunks (18 documents of 138 chunks,
  against 1–5 per document).

**Scenario for the AFTER.** Normattiva-nemo's rebuild in the legal queue, after this deploy: the same corpus and
the same chunker. Read the batch lines' parse / index / the rest split, because the old lines carry it only 4
times. Compare chunks/s and seconds per batch at equal chunks/doc. pubmed and wikipedia should show the same or
more chunks per commit.

**AFTER:** pending.

## 2026-11-14 — idle tables compacted (operator: "Always compact tables regularly during idle times"; app/store/vector_index.py `idle_compact_due`) — BEFORE (deploy pending)

**Scenario (BEFORE).** The index maintainer compacts a table only past a count of SMALL fragments (under
100,000 rows each, lancedb's measure): 256 for the light pass, 4,000 for the full one. A finished table under both
stays in pieces for good. On the node (2026-11-14, `vector_index.stats`):

| table | rows | dim | fragments | unindexed | dense leg |
|---|---|---|---|---|---|
| normattiva | 7.96 M | 2,048 (half) | 201 | 35,459 | 9.77 s |
| normattiva-DAR | 8.21 M | 768 | 13 | 395 | 0.24 s |
| wikidata | 10,997,518 | 2,048 (half) | 218 | 220,606 (4 deltas) | not measured |

The two legs differ in dimension too, so the 201 fragments are a suspect, not a cause: the operator's compaction of
the live Normattiva table, timed with the same grid before and after (München, 2026-11-14), is the measurement.

**The change.** A table whose rows and fragments have not moved for a whole index pass (VECTOR_INDEX_REFRESH_S,
30 min) and that holds more fragments than `ceil(rows / VECTOR_INDEX_FRAGMENT_ROWS)` is given the full compaction
(`compact`, Lance's `compact_files`, the index remapped by Lance), after the index work and only when the light and
full thresholds did not fire. Once per shape: the count it leaves is remembered per table path, so it runs again only
after a write; one that did not compact is retried a pass later. Tables under the index's 100k rows too. Cost: the
full pass rewrites the fragments it merges (wikipedia's 155 GiB: 40–51 min of ~10 cores, 2026-09-17), on the
maintainer thread at nice 10, when no writer waits.

**AFTER.** To fill after the deploy: the first idle compaction's log line per table (fragments before and after,
seconds), the dense-leg latency on normattiva and wikidata with the same grid, and worker restarts over the pass.

## 2026-11-14 — a searched table left in the build area moves to the data pool by itself (app/store/vector_index.py `take_over_due`, `take_over`) — BEFORE (deploy pending)

**Scenario (BEFORE, München, 2026-11-14, the same 20 vectors, refine 30, mean ms).** Normattiva was made as
`normattiva-nemo` in the build area (ssd3, Samsung 870 QVO SATA) and renamed onto the searched name by hand on 11-13
(`hold collection rename`). The rename carried the link, and nothing moved the table off ssd3. NeuRIS had stayed there
since it was made. Only case F's swap and a hand `hold vectors move` ever moved a table.

| live Normattiva | k=100 | k=400 |
|---|---|---|
| ssd3, 201 fragments | 2,031 | 5,012 |
| ssd3, 31 fragments (compacted) | 1,989 | 5,121 |
| ssd4 NVMe, 31 fragments (`hold vectors move --to hot`) | 180 | 330 |

The fragments did almost nothing; the drive made it 11–15× faster. G3 ran right after the copy, so its cache may be
warm.

**The change.** The index maintainer moves a table that is behind a link into the build area, once no write has
touched it for a whole pass (30 min), with `vector_place.move` (copy, verify, atomic switch, source removed,
resumable). The collection is not paused: the worker holds its lock, and `rewrite` stands its own vector writers down
for the move. A paused collection is skipped (case F's successor waits for its swap). A refusal (room, a writer) is
logged and tried again a pass later. `hold collection rename` now says when the table stays in the build area and
what moves it.

**AFTER.** To fill after the deploy: EUR-Lex's move line once its embedding drains (bytes, seconds), and a dense
search on it before and after.

## 2026-11-16 — the card's eviction by the oldest REAL use, chosen by Louise before the reclaimer (app/engines/model_evict.py, app/engines/model_use.py) — BEFORE (deploy pending)

**The operator's rule (2026-11-16, verbatim).** "Evinction policy: some embedders have not been used in a long time;
those ones shall always be evincted instead of the ones that are actively used, either for embedding of for
querying. A crowded GPU is a good benchmark for an effective evinction policy".

**Scenario (BEFORE, München, the last 12 h of LocalAI's log, `docker logs ix-localai-localai-1 | grep WatchDog`).**
Node running, the B70 crowded (the resident set preloaded, corpus embedding on demand), LocalAI's memory reclaimer
at 0.95. It evicts the unpinned model with the oldest `lastUsed`, and `lastUsed` moves on ANY request.

| | |
|---|---|
| reclaimer evictions in 12 h | 10 |
| of which louise-translate-madlad | **9**, each a few minutes after its last real use |
| loaded and unused for hours meanwhile | omnivoice-cpp (1.7 GB), the rerankers, vega-medcpt-*, vega-qwen3-embedding-4b (2.9 GB), vega-dar-legal-it (2.3 GB) |
| non-work requests since the 07:31Z worker restart (run check at start) | 36 to qwen3-4b, 17 to dar-legal-it and to medcpt |

Cause: Louise's own traffic counted as use in LocalAI's LRU — the keeper's preload warms (app/engines/resident.py) and the
worker's run check of 16 texts per encoder at every start — so the idle models looked recent and MADLAD, really
used minutes earlier, looked the oldest; the keeper then preloaded it again, and the next load evicted it: a thrash.

**The change.** A use record of REAL work only, every role in the one `encoder_use` table (embed, query, rerank,
chat, translation, TTS, STT/VAD; warms, run checks, gates, calibrations, verifications write nothing). Before
Louise causes a load that needs room — the keeper's preload, any cold load through `model_load.ensure_loaded`, a
question's answer models — Louise unloads the loaded, unpinned, idle models it knows, OLDEST REAL USE FIRST, until
the load fits under the reclaimer's line; a preload or a check never evicts a model used more recently than the
model it loads. One `/system` read per decision; one pin read per model unloaded.

**AFTER.** To fill after the deploy: the same 12 h count of `WatchDog` evictions (total, MADLAD's share), the
`card: unloaded …` lines (which models, how long unused), the cold loads per Ask, and whether MADLAD is reloaded
within 10 min of an eviction.

### 2026-11-16 — embed lanes starved by the snapshot views' bounds (#720) — MEASURED

**Scenario (BEFORE, München, app 7efabc6, 20:33–20:43Z, wikipedia alone on the B70, bge-m3, parallel:1).**
37.2–41.8 chunks/s at 41–49 % card busy. Through LocalAI the same texts cost 8.6 ms each (~116 chunks/s). Engine
gaps ≥ 64 ms: 864 of 22,377 calls, about one per request. py-spy `--gil` 60 s: the GIL was held 57.8 s, 94 % by the
embed pool in `possession.holding` → `Snapshot.lookup_order` → `_keyed`; the `coalesce-wikipedia` lanes got 0.5 %.
Cause: `seeder.current_snapshot` gives each caller a `copy.copy` view, and `_keyed` made its cache on the view, so
every document re-keyed and sorted the 26,551 parts (34.8 ms first, 59.7 ms on a new view, 1.5 ms cached).

**The change (#720, deployed 7feec0e).** The cache is made on the shared header before the copy; every view shares it.

**AFTER (21:50–21:58Z; 21:48–21:50 excluded: a person's query held the claim; bge-m3 reloaded at 21:50:10).**
85.9 (with the load), 107.7, 78.7 and 102.4 chunks/s over 2-minute lines: about 2.5× BEFORE. Card busy 88–96 %
in six of seven minutes, and one unexplained minute at 42 % (21:55Z). Engine gaps ≥ 64 ms: 224 of 45,041 calls
(0.5 %, from 3.9 %). GIL held 9.3 s of 30 s, with `_keyed` gone from the top. The next holders are
stats-publisher (34 %) and share-fetch (14 %), both re-reading and re-serialising Codex files. vega-batch.md §6.

## 2026-11-17 — the update by cadence: a maintainer that runs each collection's update at night (app/hold/update.py, app/node/worker.py `_update_keeper`) — BEFORE (deploy pending)

**Scenario (BEFORE).** Nothing acts on a Codex's `update` block. wikipedia holds its 2026-10 snapshot (records of
the Codex's first run; STATUS has 2026-09's: 74,811,753 records, 37,501 parts, `snapshot create` 39 min 15 s, peak
7.6 GiB, a 1.9 GB snapshot file), 11 languages, `slices = "all"`. Its dumps per run, as the spec DECLARES them
(`specs.WIKIPEDIA_SPEC.estimated_bytes["all"]`, HEADs of 2026-09-14 and 2026-10-18 — declared, not counted):
72,994,976,772 bytes of multistream dumps and indexes + 1,064,488,197 of page_props = **74.06 GB**, where
collection-updates.md §1 says "about 62 GB" (not counted either). The first `hold collection update wikipedia
--dry-run` on the node lists the run and states what it fetches; the files carry no size until fetched, so its bytes
are the declaration's until then.

**The change.** At night only (the node profile named `night`, `UPDATE_PROFILES`; 00:00–06:00 on a node without
profiles), one collection at a time, every UPDATE_BEAT_S (300 s), the keeper runs `louise hold collection update
<name>` in a process of its own: the steps due → fetch → run → records → snapshot → embed → old-run, each recorded
in `state/update.json` after its commit. The collection is PAUSED for the three steps that need its writers (the
scan of the new run, the records build, the snapshot) and resumed after. What it costs per beat when nothing is due:
`load_all` (already per round) and, per dated-dump collection, a marker read and the newest snapshot's id; the
origin is asked (an index of runs and one dumpstatus.json per held wiki) only once the cutoff has passed, and then at
most once an hour while it waits. Per round, everywhere: `current_run` adds a listing of `snapshots/`, a stat and a
marker read per dated-dump collection (its snapshot's run read once per file, from the tail).

**AFTER.** To fill on the node, per step of the first update (wikipedia, 2026-11): wall time, bytes fetched and the
fetch rate against the budget, the scan's counts (seen / changed / relocated / withdrawn) and its time, the records
build's records/s and how many lines it parsed against how many it carried (cores busy: `docker top`, the cgroup's
`cpu.stat`), the snapshot's time and peak memory, parts re-issued (expected: all, since every line's `origin` names
the run), the delta's counts, the embedding the changed records cost, free space before the fetch and after the old
run's deletion.

**The scan of a new run on the parse pool (same branch, 2026-11-17) — MEASURED here, synthetic.** A new run moves
every page's signature, so its scan is all fetch-and-hash: the page in the new run and, where the row never recorded
a hash, its copy in the old run (`discovery._held_hash`). BEFORE, that ran on the scan's one thread whatever
PARSE_PROCESSES said; AFTER, `discovery._hashes` sends each batch's moved refs to the parse pool
(`parallel.compute("discover-hash")`, cut along the multistream chunks). Scenario: this 4-core container, nothing
else running; a synthetic trwiki of 50,000 pages in streams of 100 (18.2 MB of run on disk, page_props for every
page), run A scanned (no hashes recorded), then run B (3,440 pages changed, 500 gone, 500 new) scanned from a copy of
the same state each time; tool: the branch's measure script (scratch, not committed). Wall time of run B's scan:

| PARSE_PROCESSES | BEFORE (s, warm) | AFTER (s, two runs) | pages/s AFTER |
|---|---|---|---|
| 1 | 30.3 | 29.7, 28.1 | ~1,750 |
| 2 | 29.4 | 22.0, 21.1 | ~2,340 |
| 3 | 28.1 | 15.8, 16.6 | ~3,120 |

Decisions identical in all nine runs (the manifest's uid, path, txt_hash, marks and error digest
`d2ce8f161321f4ff`, 50,500 rows; 3,440 changed, 46,060 relocated). What stays serial: the enumeration, the row
reads and the writes. On the node: the same table on wikipedia's first update, with its real pages (~60 M) and
PARSE_PROCESSES as deployed.

## 2026-11-17 — the annotations cascade: one round decides every annotations update (app/hold/cascade_keeper.py, in the worker's claim index keeper) — BEFORE (deploy pending)

**Scenario (BEFORE).** The claim index keeper ran `annotation_methods.maintain` every 300 s and whenever a collection
file changed. Per pass, for each collection with a method, it ran `due()`. That call resolves the collection (it
parses every held Codex), samples its claims (cached per snapshot), lists the target's and its own snapshots, reads
the method marker, and reads the first claim of the first part while no marker matches. Nothing woke a collection of
claims given by hand, or a method's inputs. Measured here (this 4-core sandbox, nothing else running, median of
5 × 300 calls, tool: a scratch harness, not committed): `due()` costs **4.3 ms** at 1 snapshot and 2 claims, and
**12.9 ms** at 409 snapshots and 2,000 claims. It grows with the snapshots held.

**The change.** The same thread runs `cascade_keeper.keep_round` instead (collection-updates.md §4 "As built: the
keeper"). Each annotations collection's decision is a function of its markers (`woken.json`, `method.json`, the
sources' `update.json` and `published/<id>.json`), the snapshot listings (one stat of each directory, relisted when
it moved, git's racy rule) and the open period. It is not taken again while those are the same. The runs are what
`maintain` ran, in the same children, plus a re-check of hand-made claims when a declared source publishes.

**AFTER (synthetic, same harness).** A settled round costs **0.46 ms at both sizes**: 1 snapshot and 2 claims, and
409 snapshots and 2,000 claims. The cost test counts 0 parts, 0 SQLite connections and 0 snapshot listings. The first
round after a start costs 2.4 ms and 4.5 ms (the graph, the listings and each collection's claims' pin, read once).
On the node, to fill in: the round's time from the worker log, and the first cascade, wikipedia's next published
snapshot into wikipedia-articles. Record the method and update wall times and the peak RSS of each child, as
annotation-methods.md asks.

## 2026-11-17 — the whole re-check of a hand-made annotations collection on the node: the BEFORE of the cascade's re-checks

**Scenario.** `louise hold annotations update wikipedia-articles --dry-run` on the live tree b747b20 (#729
deployed). This is the whole re-check the cascade runs when wikipedia publishes past the claims' pin
(collection-updates.md §4). Measured by München at 06:47Z in a quiet window with `/usr/bin/time -v`. Every
collection was resumed, and wikipedia's embedding was idle (its embed mode had just been set to lazy), so the card
competed with nothing.

| what | value |
|---|---|
| claims / ends | 12,326,519 / 24,653,038 |
| wall | 397.5 s (6 m 38 s), rc 0 |
| CPU | 2,294.5 s user + 292.2 s sys, about 6.5 cores on average |
| peak RSS, the largest child | 3,466 MiB |
| peak workspace | 8.2 GiB on ssd4 (/data), 0.2 GiB on ssd3, 0 on tank; free space sampled every 10 s |

The model in collection-updates.md §4 said ~19 min on 3 processes, so the node is about 3× faster, at ~6.5 cores.
This is the BEFORE. The AFTER is the first real re-check that the cascade starts: wall, peak RSS and workspace from
the worker log and `woken.json`. The full output is on the node at /mnt/ssd3/louise-build/quiet-run/dry.out.

## 2026-11-17 — the current dump only, and the mend: a dump off the origin's md5 is mended by its bad bzip2 units, never fetched again whole (app/acquire/repair.py, app/hold/update.py, app/hold/cascade.py) — BEFORE (deploy pending)

**The rule** (operator, 2026-11-17, verbatim): "if the current dump fails, don't use an old dump (that should have
already been integrated thus it's pointless); retry gently to fetch it with the already agreed policy. If available,
a resume is always preferable over a dumb full re-download." Branch `current-dump-only`; collection-updates.md §6.

**BEFORE.** A wikidata dump whose md5 missed its sums line was removed whole (103,755,108,222 bytes, the probed
20261109 dump) and its row left done, so the next night did not fetch it and failed on the missing file; had it been
fetched, it was 103.8 GB again. A wikipedia dump was held to no checksum. A partial `.part` already resumed by an open
Range. A wikidata run listing `all.json.gz` without the `.bz2` was passed over after 3 days for the run before it, and
the run index dropped runs still writing their dump, so the one before looked current. A dependent waited at most 24 h
for a source's update to begin.

**The change.** The update takes the current run only, waits for it (asked again at the keeper's hourly recheck in the
night), and a newer run complete first supersedes it. After the fetch each file is held to the origin's md5 (wikidata's
sums, wikipedia's dumpstatus.json); a short file resumes from its length; a full-length bzip2 file is checked block by
block on the parse pool (64 MiB regions) and only its bad units are fetched again by Range. A dependent waits, with no
cap, while a declared source with an update by cadence holds no published snapshot of its current period. What a
settled keeper round adds per declared source: the listing's stat (already read) and, only when the source is behind,
its `update.json`.

**MEASURED here, synthetic** (this 4-core sandbox, load 0.4–1 from other sessions; a loopback origin serving Range;
one byte flipped mid-file; regions of 8 MiB and 4 MiB so the small files give the pool work; scratchpad harness
`measure_mend.py`):

| file | size | fetched again | requests | 1 process | 3 processes |
|---|---|---|---|---|---|
| wikipedia's shape: 1,500 streams of 100 pages (2.2:1) | 257,824,375 B | 171,898 B, 0.067 % | 1 Range | 39.8 s (check 37.1) | 18.3 s (check 15.0) |
| wikidata's shape: one stream, 339 blocks of JSON (10.6:1) | 23,723,088 B | 69,984 B, 0.30 % | 2 (length, block) | 8.5 s (check 8.0) | 3.7 s (check 3.2) |

Every byte fetched again was drawn from the budget (counted: 171,898 and 69,985 with the one-byte length). The check
runs at libbz2's own rate: 6.9 MB/s of bz2 a process on the wiki shape (libbz2 alone 6.4) and 3.0 MB/s on the JSON
shape. **The node's model at this sandbox's rates:** wikidata's 103.8 GB is ~49 min on 12 processes against 103.8 GB
fetched again (~86 min at 20 MB/s, ~5.8 h at 5 MB/s; the node's rate from Wikimedia is not measured); enwiki's
27.1 GB multistream ~5.5 min. **AFTER, on the node:** the first mend's `counts.mended` in `state/update.json` (bytes
fetched again, seconds) and the keeper round's time from the worker log.

## 2026-11-17 — the scheduled check holds a collection paused on its own (app/node/scheduled_checks.py `turn`, `summary`) — BEFORE (deploy pending)

**Why.** `turn` asked only the node's mode. After `dev pin-run`, the paused wikidata.next has a new snapshot,
so it is due. The worker would then check it inside its own 24 GiB cgroup while München checks it in its
own container (wikidata-entity-origin.md, step 5). That is the OOM again: two checks at once, and two
writers of attestations. 07 §7.3 holds a collection paused on its own at every stage.

**The change.** `node_state.paused_collections()` is read once a turn, from the node's store opened
read-only (`node_state.peek`, which creates nothing), and a paused collection is skipped. A store that
cannot be read runs no check that beat. `hold collection show` says "held: the collection is paused" in
`scheduled_check`.

**MEASURED here, synthetic** (this 4-core sandbox, other sessions' load; `turn` over 500 collections on the
idle path, nothing due, 200 turns each):

| | ms a turn |
|---|---|
| before (no paused read) | 1.66 |
| after, none paused | 1.34 |
| after, half paused | 0.91 |

The read is within this sandbox's noise (~0.1–0.3 ms). Each paused collection saves its snapshot read and
its due test. No query was added to a manifest.

**AFTER, on the node:** a paused collection with a due snapshot leaves no `scheduled-check.started.json`
over a night, and `hold collection show <it>` says it is held.


## 2026-11-19 — the parse pool's large-document lane (app/engines/parallel.py `compute`; EUR-Lex `PARSE_PEAK_PER_BYTE`) — BEFORE (deploy pending)

**Scenario (München, the node, 2026-11-19).**
- The worker's container has a 24 GiB cap and the profile "quiet: 12 cores", so 11 parse slots.
- The worker was OOM-killed 41 times: 35 from 08:03Z to 17:35Z, and 6 from 19:03Z to 20:24Z (memory.peak = the limit; memory.events oom_kill).
- What had work then:
  - EUR-Lex5's re-parse, resumed at 07:42Z;
  - Normattiva's full re-derive (342 k rdf/fts, until 17:10Z);
  - gutenberg's re-derive (47 k rdf / 48 k fts, 735 embeds);
  - pubmed's reset re-index (from 19:00Z);
  - wikidata's embedding.
- EUR-Lex5 was paused at 20:30Z, and no kill followed in the hour after.

**BEFORE, measured.**
- One act, 32021R2017 el (204,218,240 bytes, in a container of its own):
  - chunks: 63.1 s, peak RSS 5.25 GB (25.7× its bytes);
  - metadata: 21.4 s, 2.06 GB (10.1×).
- The worker's EUR-Lex5 fts batches:
  - 3 documents / 1,253 chunks: 351 s of parse;
  - 52 / 20,516: 2,106 s.
- `compute`'s deadline is 120 s for the whole batch, so such a batch threw the pool away and parsed itself again in the main process. The main process was what the kernel killed at 19:14Z and 20:23Z (5.75 and 6.94 GB anon).
- The 24 language versions of one act sit next to each other in rowid order, so several 4–10 GB children ran at once.

**The change.**
- A row whose `PARSE_PEAK_PER_BYTE` × `size` reaches 2 GiB is a part of its own.
- At most one such part is in flight in the process.
- It starts only when the cgroup's working set leaves room for its peak, waiting at most 120 s, then is deferred (`MemoryWait`, never an error).
- Its batch's deadline grows by 4 × 63.1 s per 204 MB.
- It is never parsed in the main process: the no-pool, single-row and timeout fallbacks defer it.
- A peak past ⅔ of the limit is the document's error (`TooLarge`), with both numbers.
- EUR-Lex declares 26.

**AFTER.** To be completed after the deploy:
- the kill count over 24 h with EUR-Lex5 running;
- EUR-Lex5 rdf/fts docs/s against today's 18/s;
- the lane's deferrals per hour.

**AFTER, first night (d3f6d87, live since 2026-11-19 22:14Z; München).**
- Nine OOM kills in the worker container, 03:39Z to 04:08Z; the worker restarted at 04:08:02Z (RestartCount 3).
- The killed processes' anon-rss: 6.16, 5.39, 5.27, 7.22, 6.89, 4.71, 4.50, 4.50 and 8.63 GB.
- Just before, EUR-Lex5's fts alone, every other collection idle:
  - 232 documents / 3,197 chunks in one commit, 122.5 s (parse 120.1, parsed ahead);
  - 9 documents / 142 chunks, 179.4 s (parse 140.0).
- The lane did what it was built for, but it counts one row of ≥ ~82 MB. The 40–82 MB acts went through the ordinary pool, several to a part, eleven slots of them, and a child holds every result of its part beside the parse in hand.

## 2026-11-20 — the parse pool's memory: parts cut by estimate, one budget (app/engines/parallel.py `compute`) — BEFORE (deploy pending)

**The change** (the commit after #780):
- A part of a plugin that declares `PARSE_PEAK_PER_BYTE` is cut where its rows' estimates sum past 2 GiB (`PART_PEAK_BYTES`). Its estimate is the sum of its rows', which covers the results a child keeps.
- Every part in flight reserves its estimate from one budget per process, ⅔ of the cgroup's limit (16 GiB under the worker's 24 GiB).
- A part that does not fit waits for parts in flight to finish: at once where its batch has some, at most 120 s where it has none. It is then deferred (`MemoryWait`), never parsed in the main process.
- A parse child's `oom_score_adj` is 500, so the kernel takes a child before the main process. Three of the nine kills took the main process.
- The OOM hold records the watcher's last 5 s sample of the cgroup's processes (RssAnon, oom_score_adj, command), the sample at the kill, and the reservation in flight.
- Measured, not assumed: glibc gives lxml's memory back after a 64 MB parse (RssAnon 391 MB at the peak, 73 MB after, with or without `malloc_trim`). A child's high-water mark is not what it keeps.
- Nothing moves for a plugin that declares no peak, or where no cgroup limit reads.

**AFTER.** To be completed after the deploy, EUR-Lex5 running:
- kills over 24 h;
- MemoryWait deferrals per hour;
- EUR-Lex5 fts docs/s against the 232 documents in 122.5 s above;
- the largest process in the samples.

## 2026-11-20 — the parse pool admits by the cgroup's measured room (app/engines/parallel.py `_reserve`) — BEFORE (deploy pending)

**BEFORE, the first OOM hold (ba84645, #781's budget live; München, oom-hold.json).**
- Held since 14:42:50Z. The kernel killed two parse children, 2.9 and 2.5 GB anon RSS, oom_score_adj 500. The cgroup's peak was 24.0 GB; memory.events since the deploy: oom 4, oom_kill 2.
- In flight: 7 fts parts, all EUR-Lex5, 4 rows each (mostly ~17 MB acts), 280 MB of source. Estimates 0.59–1.7 GB each, 7.12 GB in all, inside the 16 GB budget.
- The sample 7 s before: the main process 4.12 GB, and 11 children at 1.88, 1.66, 1.64, 1.56, 1.51, 1.44, 1.08, 1.08, 1.04, 0.84 and 0.69 GB. That is ~18.5 GB, with 11 children for 7 parts.
- Reading: #781's budget counted only the estimates in flight. The main process and what each child KEEPS between parts (their plugin caches: 12 idle children held 10.8 GiB on 2026-10-28, `release_idle`) were outside it. The two killed held their keep plus their part.

**The change.**
- A part is admitted only where the cgroup's working set (current less inactive_file), plus every estimate in flight, plus its own, stays within 85 % of the limit (20.4 GB of 24 GiB).
  - It is never exempted, even with nothing reserved. Where it does not fit, the part waits at most 120 s, then is deferred.
  - Estimates in flight are counted whole, so what of them is already resident counts twice. This is the safe side; the cost is fewer heavy parts at once when the children are large.
- A batch that deferred a part for room stops the pool's children (`recycle_for_room`). It does so only where no other batch, of another collection or of another stage of the same one, is inside the pool. The next batch starts fresh ones.
- A batch of ONE row whose estimate passes 256 MB goes through the pool's admission. Before, it was parsed in the main process unmeasured.
- A child that ran a part with an estimate, and holds more than 512 MB after it, collects and calls glibc's `malloc_trim`. Each give-back of ≥ 64 MB is logged ("[parse pool] child … gave back …"), so whether a keep is free heap or held caches is read off the log, not assumed.

**AFTER.** To be completed after the deploy and the release, EUR-Lex5 running:
- kills over 24 h;
- deferrals for room per hour, and the recycles' lines;
- the give-back lines (MB per part);
- EUR-Lex5 fts docs/s against 232 documents in 122.5 s;
- the largest process in the samples.

## 2026-11-20 — a large part in a bounded process of its own; the chunker's encode bounded (app/engines/parallel.py `_LaneTask`, app/format/chunking_legal.py `_spans`) — BEFORE (deploy pending for the lane)

**BEFORE, the second OOM hold (05cc32a, 21:44:03Z; München).**
- One kill; the cgroup at 24.0 GB.
- In flight: one EUR-Lex5 fts row, 32018R0688 el, 128 MB, estimated 3.25 GB (26×).
- The killed child held 11.16 GB anon, 87× its bytes. It sat beside the main process at 4.21 GB and ten children at 0.86–0.94 GB.
- #785's admission worked on the estimate; the estimate is not a bound.

**Measured (tools/measure/parse_peak.py, #786; own 16g containers).**

| Act | Size | metadata | chunks | fts |
|---|---|---|---|---|
| 32018R0688 el | 128 MB | 2.93 GB (21.8×) | 11.18 GB (83.2×), 54.3 M characters | = chunks |
| 32021R2017 el | 204 MB | 1.97 GB (9.7×) | 5.18 GB (25.4×), 23.6 M characters | = chunks |

- ~206–219 bytes a character: the peak followed the text, from one encode of a whole section.

**Done, live as 92bba7b since 23:05:08Z (#787).**
- The chunker's encode is bounded to 200,000 characters.
- Identical by construction for the pinned tokenizer. Held identical on the node:
  - EUR-Lex5: the 50 largest, the two acts, 300 sampled;
  - Normattiva: 282 + 30;
  - NeuRIS: 271;
  - legi_F: 30.
- 0688's chunks rise after it: 2.94 GB (21.9×), against 11.18 GB before.
- EUR-Lex5 resumed at about 23:3xZ.

**The change (this row).**
- A large part runs in a process of its own, used once. Its RLIMIT_DATA is the room its admission granted.
- Past it, the process fails alone:
  - a MemoryError in Python;
  - a SIGABRT from Rust: the pinned tokenizer under the limit prints "memory allocation of 67108864 bytes failed" and aborts, measured here.
- The row is then asked again with twice the room. Past ⅔ of the limit it is the document's TooLarge error.
- A cgroup kill is still the hold's.

**AFTER.** To be completed after the deploy:
- kills over 24 h;
- MemoryWait and TooLarge from the lane, per day;
- the lane's spawn cost per large row, against its parse time.

## 2026-11-22 — the vector index's unindexed tail, refreshed sooner: a trial on the existing thresholds (`VECTOR_INDEX_REFRESH_MAX_ROWS`, `VECTOR_INDEX_REFRESH_ROWS`) — BEFORE (trial pending)

**Why.** Every dense search scans a table's unindexed rows flat, in the
asking process. In the web that is the question's memory peak (operator,
2026-11-22: the web "should be less than 1GB"). München, c40eb74 (live #812),
a throwaway web container with the live image and env, one question:
- memray, wikidata: peak 1.543 GB, 75.6 % in Lance's native threads;
- one leg at a time, peak / held / after a trim:
  - wikidata dense: +1,670 / +1,060 / +129 MiB in 11.9 s;
  - wikidata hybrid at depth 50: +1,783 / +1,275 / +44 MiB;
  - pubmed dense: +328 / +328 / +221 MiB in 10.0 s;
  - the fts legs: +150–200 MiB.
- Unindexed (index_stats):
  - wikidata 353,401 of 20,196,239: 353 k × 1,024 × 4 B ≈ 1.4 GB, matching its dense peak;
  - pubmed 45,474 of 41,434,034;
  - wikipedia and gutenberg 0.
- By design (`vector_index.refresh_due`): a delta is due at max(50 k, min(2 % of the table, 500 k)) unindexed rows. That is 404 k for wikidata and 500 k for pubmed. A QUIET table (no new rows for a pass) refreshes only at the 50 k floor, so pubmed's 45 k stays scanned by every question. The 500 k cap was set on 2026-11-08 for latency (~0.72 ms a 1 k rows); its memory was not weighed.

**BEFORE (live, 2026-11-22 ~19:00–19:20Z).**
- Scenario: the node running, wikidata embedding, the EUR-Lex5 drift run on 8 CPUs beside it.
- The same 5 /api/search questions:
  - web anon 968 MiB before, then 1,610 / 1,286 / 2,127 / 2,096 / 1,873 MiB after each;
  - 30.9 / 27.7 / 24.5 / 34.0 / 25.5 s each;
  - the idle trim then took it to 729 MiB.
- Embed rates over 10 min: wikidata +7,881 rows (~47 k rows/h; the batches at 15–22 chunks/s), pubmed +0.
- A delta refresh's duration on these tables: not in any surviving log. The deploys recreated the worker. The only point of comparison is normattiva on 2026-10-23, 93 s for 591,591 rows.

**The trial.** The operator, 2026-11-22: "Trial".
- The worker's env only: `VECTOR_INDEX_REFRESH_MAX_ROWS=65000` (~256 MiB of 1,024-d float32) and `VECTOR_INDEX_REFRESH_ROWS=40000`, then a restart. No code.
- Wikidata's 353 k and pubmed's 45 k tails are due at its next pass; after that, wikidata about every 1.4 h at today's rate.

**AFTER, first part (live from 20:44Z; München).**
- Both settings were unset before (500,000 / 50,000). They were set in the worker's env only, through app.update after a config backup. The web has neither.
- The first refresh came 33 min after the restart, at the worker's first maintenance turn:
  - wikidata, 21:17:00Z: 398,035 unindexed of 20,240,873 (45 fragments) folded in **in 90 s**; 1,301 remain; 4 deltas merged into one (2 indexes).
  - pubmed, 21:19:41Z: 45,474 of 41,434,034 (58 fragments) folded in **in 8 s**; 0 remain; 4 deltas merged into one (2 indexes).
  - ~0.23 ms a row for wikidata, against normattiva's 0.16 (2026-10-23).
  - The worker's anon at refresh: not read (the sampler took docker-init's pid).
- The same 5 /api/search questions, live:
  - the web started cold at 123 MiB, restarted by the same app.update;
  - 55.9 s (the cold first), then 22.1 / 22.0 / 25.7 / 20.5 s, against 24.5–34.0 s;
  - anon after each 795 / 1,283 / 1,254 / 1,595 / 1,400 MiB, against 1,610 / 1,286 / 2,127 / 2,096 / 1,873.
  - The scenario differs from BEFORE: the web was freshly restarted here, and the node was running before phase 4.
- Still to come (München's night watch to 07:00Z, /root/measure/index-trial/night-log.txt): the refreshes over hours of wikidata embedding, how many, and their durations. Embedding resumes after phase 4 and M1/M2.

Then the permanent form goes to the operator: a byte cap on the tail, which also folds a quiet table's whole tail.

## 2026-11-24 — what was in flight when the pool failed is parsed in processes of its own

**Scenario and BEFORE (live, 15:47–16:11Z; München).** The node running;
EUR-Lex5.next in rdf and fts (fts batches of ~450–500 documents, 16–18 s
each), legi_F and wikidata embedding, the other collections caught up.
- 15:48:11Z the last fts commit of EUR-Lex5.next; 15:49:52Z the last log
  line of any collection; then "[parse pool] TimeoutError: the parts that
  answered kept, the others computed in-process (a heavy document deferred)
  (failure 1 of 3)", and nothing until the restart by hand at 16:10:30Z.
- One thread at 99.9 % of a core for 19 minutes; py-spy twice, three minutes
  apart, the same frame (`_occurrences`, app/refs/eurlex.py, under
  `parallel._in_process`); every other thread at 0 %; 0 embedding requests
  at LocalAI in those minutes against 2,038 in the 20 minutes before;
  `docker restart -t 45` took 46 s (killed).
- The document: hu 32007L0019, 159,976 bytes. Reproduced off the node from
  its public text: no answer in 60 s; 0.01 s with #858.

**The change.** `parallel.compute` and `compute_pages`: the parts in flight
when a batch's wait fails go to `_isolated` (processes of their own, two at
a time, PARSE_TIMEOUT_S + 10 s each; a part, then its rows alone) instead of
`_here` / `_compute`. Nothing on the success path, no query, no new wait
without a bound and a stop.

**What the tests give** (no node number exists for a path that runs only
after a failure).
- tests/test_parallel_watchdog.py: a row that never answers, in the pool
  and alone, with PARSE_TIMEOUT_S 0.3: answered as an error in under 5 s,
  0 rows computed in the calling process, the pool's failure count back at
  0; its part's and the row's own process terminated.
- tests/test_parallel_exit.py, real processes, a parser that sleeps for an
  hour on one row: every other row in order, that row an error, exit 130,
  the last process it hung in gone, in this interpreter and in 3.12.

**AFTER, to read on the node** (nothing to measure unless a pool failure
occurs): any "[parse pool] … were in flight: parsed again in processes of
their own" line, with the seconds to the stage's next commit, and whether a
"did not come back from a process of its own" line names a document.

**AFTER (München, live 15e84e9 since 19:43Z, the pattern's fix #858 with
it).** EUR-Lex5.next resumed at 21:41:33Z after the evening's pass: hu
32007L0019 and its two corrigenda indexed within the first minute
(fts_done 1; 36, 4 and 4 chunks), no error. In that time no "[parse pool]
TimeoutError", no "in flight" and no "did not come back" line: the fallback
has not run on the node, as expected with the pattern fixed. The count of
the pool's failure lines per collection over the first hour is München's to
add.

## 2026-11-24 — the text index's look-ahead walks a carried collection's rows too

**SCENARIO.** EUR-Lex5.next, step 6 of its re-creation (Legal): every
document carried, so embedded already, its metadata (rdf) and its text index
(fts) both pending and interleaved on its pipeline thread; a slice of heavy
acts (annexes of 7 MB of Formex a file, packages of figures). Profile night,
12 cores; pool 11 children; FTS_OVERLAP=1, FTS_BATCH_DOCS=100. Beside it:
wikidata's index maintainer (74 % of the index turns), legi_F, the
collection's own startup scan walking ~970 k unit directories on the SATA
SSD the stages read (sde, 66 % busy; Legal's fix for that walk is 38720e9a
and goes out in the same deploy — it is not a scheduling change). Live build
15e84e9. München, read-only.

**BEFORE** (21:55:43–22:09:44Z, 841 s of wall, the worker's own lines):
- fts 12,495 documents in 613 s of stage time (73 % of the wall), 374 s of
  it waiting for its batch's parse; rdf 12,460 documents in 252 s (30 %).
  About 890 documents a minute (550 in the half hour before).
- The 21 printed fts batches: 4,804 documents / 80,618 chunks, 264 s =
  parse 186.5 + index 76 + the rest 1; a batch 6–552 documents, parse
  0.5–16.7 s, index 0.9–5.8 s. PARSED AHEAD: 0 of 21.
- The slowest batch of the hour: 3 documents / 318 chunks, 49.9 s, parse
  49.3 — sk and es of 32008R0149, 13.96 and 13.95 MB, and a 38 KB decision.
  Alone, in a container of its own (Legal), the sk act's `fts` takes 10 s
  (tokenizer 3.7, Formex 4.6, the manifest read 1.2, entity tagging 0.6).
  In the 13 s before that commit five children each ended an fts part of
  40.0–53.3 MB ("[parse pool] child N gave back …"): some 240 MB parsed for
  a batch that wrote 28 MB. The largest fts parts of the half hour: 271.4,
  254.3, 254.0, 253.9, 253.8 MB.
- py-spy, 10 dumps of "pipeline-EUR-Lex5.next": 8 in `parallel.compute` ←
  `fts_for_rows` ← `stage_fts` (worker.py:1018), 2 in `fts.index_books`. No
  thread named fts-ahead in any.
- The pool's children, 60 s at 1 Hz: S 637, R 71, D 12 child-seconds (88 %,
  9 %, 1 %); CPU gained per child 0–22 s; ages 128–524 s; no line of a pool
  thrown away, rebuilt or off, no large-lane line. Pool 5.0 of 11 slots in
  flight over 601 s. Unit costs: fts 6.0 ms/doc, rdf 24.5 ms/doc.

**The cause.** The look-ahead walked the rows not yet embedded only
(`_FTS_NEXT … embed_done=0`; a batch holding an embedded row dropped the
chain). A carried collection has no such row (scheduling.md, pitfall 22).
Two costs, not one: the thread waits for its own batch's parse; and the
peers parsed past the chunk cap are thrown away and parsed again, because
it is the look-ahead that carries them into the next batch. A batch parses
as many rows as the MEDIAN document would fill it with and writes up to
the cap, which two long acts reach: 240 MB parsed, 28 MB written. (My
first reading of that batch — both acts in one part, one after the other —
was refuted by the pool's own lines.)

**The change.** A chain walks one class of the scope index's order, not yet
embedded or embedded (`lookahead.Chain.kind`); the batch across the two
starts none. No new query shape (`_FTS_NEXT` takes the class as a
parameter: the same index prefix, plan-checked for both at 1, 500 and 4,000
rows), no new wait. `tools/sched_measure.sh` counts the batches parsed
ahead.

**What the tests give.** tests/test_fts_overlap.py, a collection of 80
embedded rows: one parse a document and ONE parse started by the pipeline
thread (the first batch's), against one per batch on the unfixed code.

**EXPECTED, to be held against the AFTER.** The thread's own work per
cycle (rdf 252 s + fts index and marks 239 s = 491 s of the 841) is what
the parse can hide behind: the parse wait should fall from 374 s toward
the excess of a straggler over that work, the wall toward 500–560 s for the
same documents (1.5–1.7x), and the batch lines read "parsed ahead" for all
but the first after a start and the one after a class change. The pool's
CPU for the same documents should FALL (nothing parsed twice): each batch
line now says "; N more parsed, carried to the next batch" or "thrown
away", and `tools/sched_measure.sh` sums the documents thrown away — near
0 after, unknown before (dozens a batch in the heavy stretches, by the
pool's lines). The 1.5–1.7x is a floor if the repeated parses were a large
share.

**AFTER, to read on the node** (the same 15 minutes of lines, the same
slice if it is still in the heavy years — say which years): `bash
tools/sched_measure.sh 15` for the count parsed ahead and the parse seconds
in each kind; fts and rdf stage seconds and documents; ms/doc for both; the
children's states for 60 s; ten dumps of the pipeline thread. Believe
ms/doc and the parse seconds, not docs/s: the slice moves.

## 2026-11-25 — a collection's resume asks for the scan its pause cut short; the slice-scope wait says where it is

**SCENARIO.** EUR-Lex5.next (970 k units, one-thread scan of 28–55 minutes),
node running, three other collections at work. Paused by München's monitor at
07:29Z, 22 minutes into its startup scan (Legal's rule: a row inserted);
resumed at 07:36:29Z.

**BEFORE** (München, from the node's log and a thread dump): the scan ended
07:32:12Z with "discovery interrupted (stop requested) — progress committed,
resumes next scan {'seen': 742001, 'added': 1881, 'changed': 321, 'withdrawn':
1249, 'secs': 1683.4, 'interrupted': True}". After the resume: "embed producer
started", "pipeline thread started", no "corpus scan" line and no scan thread
among 112; the slice pass at row 970,426 of MAX(rowid) 980,178; the stages
selected nothing. It stood until a `docker restart` of the worker at
07:50:35Z (14 minutes; the interval's request would have come about 13:04Z).

**CHANGE.** Scheduling pitfall 23: the scan is owed to the collection's
resume; the wait behind the slice scope says "row N of M" and asks for a scan
when none is running or asked for, once every 300 s. A scan says where it is
once a minute (`DiscoverState.say`, the orchestrator's count, a heartbeat for
a source that walks in silence). Cost counted here, not on the node: the
progress count is 96 ns a unit (93 ms over 970,000 units); the wait costs one
dictionary lookup at an idle pass between two periods.

**EXPECTED.** After `node pause <collection>` during a scan and `node resume
<collection>`: a "corpus scan (resume: its pause cut the last scan short)"
line within one round of the resume, and no restart. While the stages wait:
one "waiting for the slice scope: the pass is at row N of M …" line every
five minutes.

**AFTER.** Owed: München's reading the first time a collection is paused under
a scan on this build.

## 2026-11-25 — a collection yields to the worker's memory by itself

**SCENARIO.** The node as on 11-24/25: EUR-Lex5.next's rdf and fts with heavy
units beside Normattiva, legi_F and NeuRIS at work, one worker cgroup of
24 GiB. Until now München's monitor held the rule (pause over 21,500 MiB of
`anon`, resume under 18,000).

**BEFORE** (München's samples, usage / anon in MiB): the highest under the
rule were 18,959 / 17,303, 17,734 / 17,412 and 17,469 / 16,356, all in the
night's run of 11-24 (21:41–23:29Z, the stages working); the morning's scan
and its apply 11,283–13,711 / 9,824–13,340. THE RULE NEVER FIRED: 0 memory
pauses since it was set (04:35Z). The one real kill of these days (11-23) was
a records build run by `docker exec` inside the worker's cgroup: memory that
was not the pool's.

**CHANGE.** Scheduling pitfall 24, `app/engines/memory_yield.py`: a watcher of the
worker's own cgroup every 10 s; at 87.5 % of the limit (21,504 MiB) the
collection holding the most of the parse pool in flight yields, the next
heaviest after 120 s still over; all go on under 73 % (17,940 MiB); a yield
with nothing of its collection in flight and the memory still over ends after
600 s, saying the memory is not the pool's.

**EXPECTED.** Nothing, on these readings: the lines are above everything the
samples show. If it fires: "[node info:memory] memory: <collection> yields —
the worker holds N MiB anonymous, over 21,504 of 24,576; it has the most in
the parse pool — …", the collection's own "yielding to the worker's memory …"
every five minutes, and "… goes on — … under 17,940 …; it yielded for S s".

**AFTER.** Owed, and only an event gives it: the first yield's lines, the
`anon` curve across it (does it fall, how fast), and how long the collection
stood. Until then München's monitor stays as a second pair of eyes, its pause
at the same line.


## 2026-11-25 — a large unit's tokenizer runs on four threads; every other pool child on one

**SCENARIO.** The node at 1249b1d9, embed mode, everything running. EUR-Lex5.next
(carried: embedded before its text is indexed) with rdf 134,618 and fts 1,491
pending, among them the 23 languages of 32018R0688 at 89.8–136.2 MB each; a
corpus scan of the same collection walking on one thread beside it (22 min
23 s, nothing to apply); the other collections with nothing in the pool
("parse pool — 1.9 of 11 slots in flight (17%) over 602s").

**BEFORE** (München, counted from the manifest and the worker's own lines).
Fifteen units of 32018R0688, 1,494,357,545 bytes, parsed in 1,513 s on the one
large lane: nine committed by one batch — "indexed 9 documents / 22637 chunks
in one commit (1513.5s: parse 1503.0, index 8.2, the rest 2.2); 91 more
parsed, carried to the next batch" (876,560,544 bytes) — and six parsed ahead
in the same minutes, committed seven seconds later (617,797,001 bytes). A
lane child lived 75–95 s and peaked at ~2.8 GiB of RSS (VmHWM 2,834,164 kB);
the worker cgroup: anon 12,875 MiB, peak 16,818 of 24,576. No unit met its
time bound; no error. Around it, 10:08–10:25Z: done 38,496 → 40,188,
rdf_pending 133,618 → 131,618 — about 100 documents and 118 rdf a minute on
average, in bursts ("23 batches, 554 documents, 26079 chunks in 30.0s of stage
time") between waits of many minutes behind large parts.

**THE CHANGE.** Two commits, one cause. The Legal session's: the legal
chunker encodes a text's spans, and a piece's units, together
(`encode_batch`; the same pieces). Architecture's: each spawned child is told
its tokenizer threads — one for a child of the shared pool and of a pass,
four (held to the profile's cores) for the large lane's child, which counts
as that many parts against the profile's cap while it runs. Legal's measure
off the node: a 28.5 M-character act on 4 cores, 63.9 s → 37.7 s, the same
30,988 pieces.

**WHAT IT DOES NOT CHANGE.** One large unit at a time; a batch still commits
at its end, so the collection's rdf still waits behind a run of large units.
Those are the next row.

**AFTER** (München, the node at 9811ca92, worker started 12:11:43Z; the first
three large text units, each timed by the pool's own "has left the parse
pool after N"): fr 32018R0688, 92,328,556 bytes, 70 s, 1,827 chunks; fr
32019R0439, 77,865,673 bytes, 85 s; it 32019R0439, 80,733,615 bytes, 86 s —
241 s for 250,927,844 bytes, 0.960 µs a byte. The staged run 5: "23 passed"
under the real tokenizer (the same pieces).
READ AGAINST THE RIGHT BEFORE: the like-for-like figure is the fifteen units
one after the other, 1,513 s for 1,494,357,545 bytes = 1.012 µs a byte — not
the 1.715 of the nine-unit commit line, whose 1,503 s held six more units
parsed ahead. So: about 5 % faster a byte on three units, which three units
cannot tell from nothing. NOT the 1.7x of the measure off the node, which
timed the chunker alone on four cores. Either the tokenizer is a small part
of a large unit's 70-86 s here (the package read, the rdf's text, the rest
of the parse), or the lane child's four threads are not at work: from the
host every pool child showed 19 threads at its most and nothing named which
child was the lane's. Memory: the highest VmHWM of any child 3,159,196 kB
(2,834,164 kB before): +11 %. No yield, no kill.
WHAT FOLLOWS: the pool's line now names a large part's pid and its peak
(the next row's instrument), so the lane child's threads and time can be
read where it runs; and the chunker's share of a large unit's time is to be
measured ON THE NODE before anything more is built on it (measuring.md: the
deployed thing, not the bench).

MEASURED THE SAME DAY, and it corrects the reading above (the Legal session's
cProfile, München running it: fts of fr 32018R0688, 92,328,556 bytes, the
live tree, its own container of 8 GiB and 4 CPUs, PARSE_PROCESSES=1; files
prof-threads-{4,1}.out):

| | wall | `encode_batch` | its share | peak |
|---|---|---|---|---|
| RAYON_NUM_THREADS=1 | 94 s | 62.7 s (217 calls) | 65 % | 2,686 MiB |
| RAYON_NUM_THREADS=4 | 72 s | 40.5 s | 55 % | 2,677 MiB |

So on ONE unit, like for like: the four threads buy 1.55x on the tokenizer
and 1.31x on the unit (94 -> 72 s; the lane ran this very unit in 70 s). The
threads ARE at work in the lane. The "about 5 %" above came from setting
three DIFFERENT units against the morning's fifteen: the two of 32019R0439
cost more a byte than 32018R0688 does. The like-for-like figure for #892 is
this table: -23 % of a large text unit's time, not 1.7x (the bench timed the
chunker alone) and not 5 %.
WHERE THE REST GOES, with four threads (72 s): the tokenizer still 40.5 s;
the ~33.5 s outside it are the same in both runs — the Formex walk
(`attributes_of` 4.7 s), `_windows` 19.0 s cumulative of which `_token_ends`
is 13,717,825 Python steps (16.9 s cumulative, one per token), the citations
1.8 s, the XML parse about 3 s. Two leads, both the Legal session's file:
`_windows` needs a token's end only at each window's cut, and walks every
token to find them; and 217 batches for 1,594 calls says most calls carry
too few texts for four threads to share.

## 2026-11-25 — a collection's embedding waits for the keeper's preload after a start

**SCENARIO.** A worker start on the node (the deploy of 1249b1d9, 09:40:28Z),
embed mode, everything running; gutenberg with embedding to do; the keeper's
set at thirteen models for Ask; LocalAI and its models not restarted (the
speech model loaded since 06:33Z).

**BEFORE** (München, the worker's own lines). 09:40:31 "embed producer
started for 'gutenberg'"; 09:40:36 "resident … preloading 13 model(s) for
Ask"; 09:40:55 the CANARY error for the query run — one context of
vega-qwen3-embedding-4b discarded, the engine's own count 1 of 492 by 10:21Z —
and 09:40:56 "GateDeferred: gutenberg: the gate's own load of
vega-qwen3-embedding-4b needs ~5,042 MiB free on the card and 1,493 MiB are",
asked again every ~6 s (2,323 / 3,817 / 2,987 / 4,481 / 2,981 / 2,983 MiB
free). "embedding PAUSED"; "10:20:41Z embedding enabled: run sha256:38c8791b…
is validated for this space — gated again". FORTY MINUTES of gutenberg's
embedding, and both of the run's statements set aside, for one start.

**THE CHANGE.** `resident.holds_embedding` / `worker_publish._preload_holds`: within
ten minutes of the worker's start (or of a resume from a mode that preloads
nothing), a collection's embedding, its gate and the at-once gate of an
untested copy wait while the keeper has not made its first beat (at most two
minutes) or is still loading. One line when the wait begins, one when it
ends.

**WHAT IT COSTS.** The seconds the preload takes, once a start, taken from
the backlog's embedding: on this node's start the keeper said its piece ten
seconds in, and the loads that followed are what the AFTER must time.

**AFTER** (München, the deploy of 9811ca92: worker started 12:11:43Z).
"embedding waits: the keeper has not made its first beat yet (2 s / 5 s after
the worker's start)" for the eight embedding collections at 12:11:46 and :50;
"resident … preloading 13 model(s) for Ask" at 12:11:51; "embedding goes on"
at 12:11:56 (five collections, 6 s after their wait began) and 12:11:59
(three, 13 s). No CANARY line and no "GateDeferred … needs N MiB free" in the
start's first ten minutes; the engine's counts at 12:22:34Z: 0 discarded for
vega-qwen3-embedding-4b (323 contexts created), nemotron (232), bge-m3 (23);
"it is discarded" in none of the 115 backend-ring files saved over the first
five minutes. gutenberg: "embedding enabled … validated" at 12:12:27, 44 s
after the start (BEFORE: forty minutes).
WHAT THIS START DOES NOT PROVE: only the app restarted, so the model server
still held the models — the preload's one cold start was vega-medcpt-article-ov,
10.7 s, ten minutes later — and the wait was 6–13 s against no real loads.
The row that proves the hold is a start on a COLD card: the first worker start
after the model server itself restarts (the engine swap). Still owed.

**THE COLD ROW** (München; the resume after the engine pass, 15:52:02Z, the
card emptied by the swap to 619655e5833b; the code live was 3e6b6cc, where the
hold did not yet cover a resume's first seconds — #900). Local times.
"16:52:02 node mode paused -> running". IN THE GAP, before the keeper's beat:
four cold starts "for corpus embedding" — vega-qwen3-embedding-4b 6.0 s
(16:52:10), nemotron 10.0 s (:13), bge-m3 10.2 s (:14), medcpt-article-ov
12.2 s (:16) — and "embedding enabled" for wikipedia and NeuRIS at 16:52:15,
all before "16:52:22 … preloading 13 model(s) for Ask". The first "embedding
waits: the keeper is still loading the models of Ask after the node's resume"
at 16:52:23 (legi_F), then :24, :26, :27, :43, :45. The keeper's nine loads —
medcpt-query 7.0 s, dar-legal-it 23.8, the 9B 7.9, madlad 12.1, tts 9.6,
rerank-nemotron 7.8, rerank-medcpt 5.3, parakeet 5.7, silero 2.4 — the last at
16:53:14. "embedding goes on" 16:53:15–19: HELD 34–55 s. A second round of
waits at 16:53:23–26 around one more load (medcpt-article-ov 5.1 s, pubmed's
resident encoder), on again 16:53:28–31. CANARY lines 0; GateDeferred 0;
wikidata had embedded 5,693 chunks by 16:54:27.
READING: on a cold card the hold costs the backlog under a minute and no run
is set aside (BEFORE: forty minutes of gutenberg). The twenty seconds between
the resume and the keeper's beat are the gap #900 closes; nothing was refused
in them here, with four embedders loading at once into an empty card. OWED on
51ae16c: the next resume shows no cold start "for corpus embedding" before
"preloading".

## 2026-11-25 — two large lanes; a batch puts at most a lane's worth of large units

**SCENARIO.** As the row above (EUR-Lex5.next's large units, the pool
otherwise nearly idle), with 452 rows of 50 MB and more still pending — 84.0 GB
(rdf 406 / 80.2 GB, fts 46 / 3.8 GB) — at 10:33Z.

**BEFORE** (the node at 1249b1d9; the row above has the lines whole). One lane:
fifteen units of 32018R0688 (1,494,357,545 bytes) in 1,513 s, i.e. ~101 s a
unit one after the other; ONE fts batch held nine of them and committed after
1,513.5 s; rdf between two such commits: one transaction of 1,000 documents;
10:08–10:25Z averaged ~100 documents and ~118 rdf a minute. Memory: a lane
child's VmHWM 2,834,164 kB; the worker cgroup anon 12,875 MiB, peak 16,818 of
24,576 MiB.

**THE CHANGE.** `LARGE_LANES = 2` (the existing `_room` and `_reserve` decide
whether the second is admitted), and a batch puts at most two large units in
the lane — the others deferred to the next round at once.

**EXPECTED, to be held against the AFTER.** Two units in flight where the
memory allows (the pool's lines: two parts "in the large lane, a process of
its own" at a time — #891's line said "ALONE", reworded here); an
fts batch with large units committing after ~2 of them (~100–200 s, less
with the tokenizer's threads of the row above) instead of nine; an rdf
transaction between two such batches. The cgroup's peak with two in flight
must stay under the yield's line (21,504 MiB anon): if `memory: … yields`
appears, that line and its numbers are the finding.

**AFTER** — owed: the fts batch lines and the rdf lines of a quarter of an
hour with large units pending; the pool's large-lane lines; the cgroup's
anon and peak with two in flight; documents and rdf a minute over the same
window. To be deployed AFTER the row above has its AFTER, one change a deploy.

## 2026-11-25 — the slice-scope pass alone, where the stages wait for it

**SCENARIO.** EUR-Lex5.next on the node at 9811ca92, embed mode: the Legal
session's step 7 (`dev rederive --release`: 632,638 rows reset, 670,333
released) at the 13:21:42Z drain; the release resets the slice-scope pass to
row 0. No corpus change.

**BEFORE** (München, the worker's lines). The release ended 13:30:21Z;
"waiting for the slice scope: the pass is at row 0 of 1,025,283 … nothing is
parsed, indexed or embedded until then" at 13:35:22Z, with a scan asked for;
"discovery done {'seen': 932896, 'added': 0, 'changed': 0, 'missing_txt': 0}"
at 13:48:26Z; "slice scope: 1025283 held, 0 not held; 243884 embedded here,
781399 not" at 13:48:40Z. EIGHTEEN MINUTES with nothing parsed, of which the
pass was fourteen seconds (the walk on other days: 22–28 minutes).

**THE CHANGE.** The wait asks for the pass alone (`PASS_ONLY`) where no scan
is running or asked for.

**EXPECTED.** After a release, or anything else that sets the pass back
without touching the corpus: "waiting for the slice scope: … its pass ALONE
is asked for now", "slice scope: the pass alone, over the manifest", and the
"slice scope: N held …" line within the pass's own seconds — about fourteen
for a million rows on this node.

**AFTER** — owed: those three lines and their times at the next release on
the node (or at a slices change in a collection's file).

## 2026-11-25 — the keeper counts a model at what its load left, and learns nothing from an over-committed card

**SCENARIO.** The node in QUERY mode since 15:56:21Z (the operator's first
switch), nothing parsed or embedded; the 35B loaded by the mode (99.2 s),
thirteen models listed by LocalAI; the worker restarted at 16:23:49Z (deploy
51ae16c) with all of them loaded.

**BEFORE** (München, `louise node resident show`, /system and the card's
counters). 16:14Z: budget 19,298 MiB (the 0.98 line 32,002 − growth 6,480 −
shared context 5,304 − penalty 919); the 35B size 21,449, COUNTED 17,247.
16:44Z: budget 19,171; the 35B COUNTED 13,275; in the budget: the 35B, MADLAD
4,850, rerank-medcpt 242, medcpt-query 251, medcpt-article-ov 308 (taken
18,928). The card: vram counter 31,544 (16:09Z) -> 32,285 (16:31Z) -> 32,417
MiB (16:44Z); gtt_mm 13,332 MiB in host memory at 16:47Z; /system then: the
35B 21,169 MiB, MADLAD 5,635, rerank-nemotron 2,844, qwen3-embedding-4b
2,429, medcpt-article-ov 312, and tts-omnivoice 1.1, dar-legal-it 0.5,
nemotron-embed 0.4, medcpt-query 0.4, bge-m3 0.4, rerank-medcpt 0.3 MiB.
"card: unloaded" lines 0; LocalAI evictions 0; one cold start since the
restart (medcpt-article-ov 6.4 s, a document encoder, in query mode) — and
again after each question: unloaded "in 0.2 s" when a person's question
holds the card, loaded back by the keeper 44 s later in 5.8 s (16:49:24Z).
What paging costs a question there (16:48:54–16:49:49Z): the dense step of a
search whose query encoder was wholly in host memory, 397 ms against 174 on
the second search (Normattiva-DAR), 366 against 78 (NeuRIS); the 35B's
decode 98.8 / 97.2 tok/s against 99.6 / 97.3 on an unloaded card.

**THE CHANGE.** `model_load.rest_of_load` and `resident._rest_size`: a model
that keeps its context is counted at the first steady reading of a load the
worker saw begin; never at a later, smaller reading of the same process. No
at-rest size and no margin sample is taken while the card is over-committed
— a model reads short of its floor on the card, or what the models take at
rest exceeds the card's total (not the sum of their largest sizes: that is
over the card in normal work) — said once per change; a model never known
is learnt only on a beat with the card at most 90 % full. The file's rests
and margin peaks of the fewest-reading rule are dropped at the first read.
With it: a chat model over the budget keeps its room (nothing below it is
preloaded into it), and no document encoder is in the set where the node
embeds nothing.

**WHAT IT COSTS.** Nothing a round: one sum over the models LocalAI lists, on
readings the beat already takes (the cost test: a beat's reads unchanged —
`/system` 3, the probe 1, the settings 1). Until a model is known again it
counts at its largest, so fewer models are in the budget for a while: on the
node in query mode the 35B at 21,449 MiB is over the budget alone, and
nothing below it is preloaded — which is what the card can hold. It unloads
nothing.

**AFTER.** Owed: `resident show` after the deploy (the 35B counted at its
largest, the line "THE CARD IS OVER-COMMITTED" if it still is), and after
the node's next load of the 35B under the worker's eyes (a mode switch) its
at-rest size as the load left it.

## 2026-12-03 — a wikidata pack pass that stops on its own is asked again at the next round

**BEFORE.** München's reading of the live node, 2026-12-03:
- **The pass.** The wikidata scan's pack pass ran 17:10:38–17:26:28Z (949.7 s). It then stopped: "container not enumerable: pack build stopped before the end; resumes next scan".
- **No reason was given.** The scan's own stop had not fired; any of its stops would have left a line. The pack writes a line when it stops on its own (no room within `ROOM_WAIT_MAX_S` = 600 s, or its pool failed), but the scan passed it no log, so every pack line was dropped. That includes its position: for 16 minutes the scan said only "still walking; 0 units taken so far".
- **When it would resume.** The scan interval was stamped 17:10Z, so the next ask was due about 23:10Z (`DISCOVER_INTERVAL_MIN` = 360). Only the 18:17Z restart for the live patch started the pass again earlier.
- **A false error.** The slice scope's `ensure_codes` raised "no class tree yet" as a PackError, and the scan logged it as "scan failed" with a traceback.

**THE SCENARIO.** Main c5078f0 (= 7b8e0a42) went live at 17:10Z. The worker was at 4–7 GiB, wikidata and pubmed were embedding, and legi_F's parts held the parse pool. The pack pass and the embed stage's preparation were both asking the parse budget for room.

**THE CHANGE.**
- **The pack's lines reach the collection's log.** Lines saying where the pass is (`pack.Position`) keep the scan's pace of one line a minute (`DiscoverState.say`). Lines saying why it waits or stops are written every time (`DiscoverState.log`, `_Progress.always`).
- **A pass that ends short on its own asks to be scanned again.** The source sets `DiscoverState.again`, and `_scan_only` owes the scan, so it runs at the next round.
- **A pack not built yet is a deferral.** `pack.NotYet` becomes `slicing.ContextUnavailable`, so the slice scope says it waits instead of logging an error.

**WHAT IT COSTS.**
- A round pays nothing: one dictionary lookup per finished scan.
- It cannot spin. A pass that ends on its own has first waited out its own bound (600 s for room with nothing computing), or its pool failed and the next pass of the process runs serial. A pass that its scan's stop ended, or that another writer holds (`derived.Busy`), is not asked again this way.

**AFTER.** Owed after the deploy:
- the pack pass's own lines in wikidata's log: its position about once a minute, and why it stopped if it stops;
- if it stops on its own, its next "corpus scan (asked again: …)" within a round;
- no "scan failed" after a stopped pass.

## 2026-12-04 — the Met's held units are adopted in their own lane, before any unit asks the origin

**BEFORE.** München's counts from the live node, main c68ae494:
- 13:02Z: 12,215 adopted and 97 fetched.
- 13:07Z: 12,815 adopted and 104 fetched.
- 13:25:56Z: 15,590 adopted and 149 fetched, 0 failed.

After the first burst the pass adopted 2,775 held units and fetched 45 in 18.9 min. That is ~147 adoptions a minute, ~62 for each unit fetched. About 100k held units were left, so ~11 h at that pace.

**THE SCENARIO.**
- The Met's first pass after its re-create: the ledger was empty and ~115k objects were already on disk.
- `held_is_current` adopts a held unit without asking the origin, and since #1196 it takes no slot.
- The pool is transfer.workers (8 by default). The Met keeps 4 connections, and a fetched unit is its object plus its images, at the budget's rate.

**WHY.** Adoption was bound neither by the disk nor by the pool's size.
- Every pool thread was soon held by a unit that asks the origin: downloading, or waiting for a slot.
- A held unit was adopted only when one of those threads let go, so ~62 adoptions came per fetch. That is exactly the counted ratio.
- A larger pool moves the stall but does not remove it.

**THE CHANGE.** `engine._adopt_lane` runs before the pool that asks the origin.
- Each unit `_adopt_held_unit` could take is tried on the pass's threads: a stat and a digest of its mark on disk.
- It is recorded as the pool records any result, with no slot, pace or budget.
- The rest go on to the pool in the pass's own order. That covers units not held, units revised in this pass, units whose bytes do not verify (fetched, as before), and every other unit.
- A fetcher that does not declare `held_is_current` is untouched.

**WHAT IT COSTS.** The lane costs what adoption already cost: one stat and one digest per held unit, now on all the pass's threads at once. A held unit whose bytes do not verify is digested twice: once in the lane, once when its fetch is tried. New objects are asked only after the lane ends. At the disk's pace that is minutes for 100k units, against the hours they waited before.

**AFTER.** Owed after the deploy:
- the next Met pass's "pass:" lines, with the adoptions per minute until the held units are done;
- the time from the planning line to the first fetched unit.

## 2026-12-06 — the read stage: a step-sister's figures read by the worker, between questions

**BEFORE.** Nothing ran on its own. met-described's figures were read only by hand
(`louise hold collection read`), in batches, each batch walking her source's snapshot from its start. No
numbers have been measured for this stage yet; §7 of docs/notes/step-read-stage.md lists the ones owed.

**THE SCENARIO.** The Met's ~517k figures, read on the 35B's weights (`group:louise-large-chat`), while people
ask questions on the same card.

**THE CHANGE.** One model pass in the worker (`app/hold/model_pass.py`, a DRR flow per producer on the card's
group) with met-described's read as its producer (`app/hold/read_stage.py`):
- one figure is a unit, and it is checked twice: the served file and the load in force, before the turn's
  first figure and after each;
- the next figure is prepared on its own thread;
- a question stops a turn between figures and closes a figure's stream;
- figures done without the model (carried, faulted, not held yet) are charged their time but teach the floor
  nothing, at most 2,000 a turn;
- the walk resumes from the cursor;
- what is not held waits on a bounded list, tried again only when its container's stamp moves;
- a turn with nothing to read releases idle.

**WHAT IT COSTS.**
- A turn costs the figures it reads: one reading-file read each (`carry`), one container index read per part
  (cached by stamp, 4 kept).
- When nothing is to read, a probe about once a minute costs a stat per container on the waiting list (at most
  5,000 entries).
- Reaching the end costs one walk of the snapshot's record parts, to prune.
- A deferral waits 60 s, doubling to 900 s.

**AFTER.** Owed after the deploy, the streamed gate and the 100-image test:
- seconds per figure (median, p90) from the "read … in Ns" lines;
- the check calls' cost per figure;
- a question's first-token latency in three cases: idle, reading, and reading with the cancel;
- the worker's peak RSS;
- the share of figures refused or empty;
- the gate's time.

## 2026-12-07 — the shelf mover: an offline collection's folder moved by the running worker

**BEFORE.** A collection's state changed by its file (the Archive tab's buttons, `hold collection state`) and
nothing moved: the folder went to the archive root, and came back, only at `hold collection state … --apply`,
an offline pass under the node-wide worker lock — the node stopped for each click.

**THE SCENARIO.** The operator shelves, boxes, unshelves or unboxes a collection from the Archive tab while the
node runs its others (operator, 2026-12-07, "C": "One click, nothing stops").

**THE CHANGE.** A worker thread, `shelf_mover.loop` (app/hold/shelf_mover.py), a beat a minute:
- each collection file read once; a collection that owes nothing costs about three stats (its folder, its
  move record, its `.back`; a boxed one also walks its emptied `index/` and each table's `_indices`);
- one owed collection at a time: the missing mount and the room asked BEFORE anything is taken; then its own
  lock, its mark (the seeder lists it without a manifest connection, its torrents go on), the seeder's handle
  waited for (`LET_GO_S` = 120 s, then deferred), no SQLite file of the folder open in the process
  (`/proc/self/fd`), and the move: `shelf.move`, the same copy, verify, exchange and journal as `--apply`;
- a SIGTERM or the file turned stops the copy within a block (`vector_place._copy_one`, `_sha`); a move not
  yet switched is given up (`shelf.abort`);
- a deferral is said once (log, the Archive card) and asked again the next beat; an error, after an hour.

**WHAT IT COSTS.**
- Idle: one TOML parse and about three stats per collection file per minute — no manifest opened, no lock.
- A move: the copy is `vector_place`'s, ~11 GiB/min inside ssd3 (storage-tiering.md §5, 2026-10-31), bounded
  by ssd3's 158 MiB/s sustained writes when it lands there and by tank1's sequential read (460–473 MiB/s)
  on the way back; one collection's folder at a time, the beat held for its length.
- While it moves: that collection is not served (offline or coming back) and seeds without its manifest
  connection; nothing else waits on it.

**AFTER.** Owed after the deploy, on the first shelf of a real collection:
- the copy's MiB/s from the journal's bytes and its times, against the figures above;
- the let-go's seconds (the seeder's handle closed);
- any deferral line and its cause;
- the worker's RSS during the copy (no growth expected: the copy streams blocks).

## 2026-12-09 — the worker's GIL switch interval, 5 ms → 0.5 ms

**BEFORE** (München, main dd7f26f0 live since 11:08:22Z; the discovery passes
after that restart, worker log):
- gutenberg-nemo: seen 0, 862.2 s;
- normattiva-nemo-1024: seen 342,130, added 0, changed 0, 117.2 s; its next pass 43.8 s;
- met: seen 145,161, added 300, changed 0, 194.9 s;
- eurlex5-nemo-1024: seen 933,268, added 0, changed 0, 1,647.6 s. That is the
  rest of a ONE-TIME re-read: its unit-day cache is keyed on a digest of
  app/plugins/eurlex/*.py and base.py, which RAGE scan A edited. Its steady
  pass is not measured yet.

py-spy `--gil`, 30 s at 11:18Z: the GIL was held 90 % of wall. Shares:
scan-gutenberg-nemo 29.7 %, scan-wikidata 14.3 %, scan-eurlex5-nemo-1024
14.1 %, stats-publisher 6.2 %. gutenberg's stacks were in
`cursor.sig_and_stamp` (the stats).

**THE SCENARIO.** Known: wikipedia's update was running, and every
collection's scan starts after a restart. Discovery runs at every start, after
a fetch lands, and every DISCOVER_INTERVAL_MIN (360). Owed from München with
the AFTER, for both windows: the node's mode and what else was running.

**THE CHANGE.** `sys.setswitchinterval(GIL_SWITCH_S)`, 0.5 ms, as the first
line of the worker's `main` (app/node/worker.py; scheduling.md pitfall 29). One
change, alone in its deploy (§6, 8).

**AFTER.** Owed, the first passes after the deploy, against the BEFORE lines:
- gutenberg-nemo's pass seconds; expected about a tenth (~90 s);
- normattiva's, met's, and eurlex5's steady pass;
- py-spy `--gil` over 30 s at the same point after the restart;
- the throughput lines over the same hour, so a cost to the CPU-bound work
  shows: wikidata's chunks/s and embed tok/s, the pack's entities/s.

## 2026-12-09 — statahead: a scan's stats asked for ahead of it (gutenberg)

**BEFORE** (München, gutenberg's pass after the 13:37Z deploy, main
90a19d2 with the GIL switch live; it began ~13:44Z and overlapped the
13:48–14:08Z engine build, so its SECONDS are not clean):
- /proc sampling of the scan thread: ~60 % of wall in `newfstatat`
  waiting on the disk (D state), ~35 % futex, ~3 % Python;
- `zpool iostat -v tank 5` ×6 mid-pass: 246 reads/s and 8 MB/s on the
  raidz1, ~55–66 reads/s per disk at ~30 KB each. These are small random
  metadata reads at a disk's queue-depth-1 rate;
- ARC at 14:01:29Z: 6.49 GB against c_max 16 GiB, held down by
  `zfs_arc_sys_free` 14 GiB; metadata 1.31 GB, arc_meta_used 1.89 GB;
  dnodes 265 MB against arc_dnode_limit 1.72 GB. Demand metadata is 99.4 %
  hit since boot, so that number cannot say this pass's misses.
- discovery-done seconds: owed. The clean set is the passes after
  this one, with the server build held (gutenberg-nemo, gutenberg, eurlex5,
  met), and the GIL switch row above takes the same set.

**THE SCENARIO.** Owed with the AFTER for both windows: the node's mode,
what else ran, and whether an engine build ran.

**THE CHANGE.** `cursor.Progress.ahead` (AHEAD 64 containers, AHEAD_THREADS
16), wrapped around gutenberg's walk of its book directories. This is
pitfall 30. The scan's answers are unchanged, because the threads' stats
are thrown away. One change, alone in its deploy (§6, 8).
EUR-Lex's unit walk is not wrapped yet; it takes the same method once this
row shows the gain.

**AFTER.** Owed, for the first clean gutenberg and gutenberg-nemo passes
after the deploy:
- discovery-done seconds against the clean BEFORE set;
- `zpool iostat -v tank 5` mid-pass. A deeper queue shows as more than ~60
  reads/s per disk. If it stays ~60, the vdev's queue was not the limit
  and the gain is elsewhere;
- the scan thread's /proc sample (D state share);
- arcstats demand_metadata_misses, after minus before the pass;
- one wikidata chunks/s line over the same hour, so a cost to the
  CPU-bound work shows.

**THE NEXT LEVER, not changed here.** An ARC that keeps gutenberg's
dnodes between passes would turn its disk reads into memory hits. That
means `zfs_arc_sys_free` or a metadata limit on the host, which is the
operator's call, asked with these numbers once this row is complete.

**AFTER, IN PART** (München, scanrows2, `/root/measure/scanrows2/summary.txt`,
2026-12-09 evening). Clean conditions: no retry (held after its OOM), no
builds, the node acquire-only, tank at 94 r/s before. All four passes
saw 0, added 0, changed 0.

| pass | build | ARC | seconds | demand_metadata misses | r/s per disk |
|---|---|---|---|---|---|
| 1 | A, 90a19d2 (no statahead) | cold | 1,148.6 | 170,275 (147/s) | 38 / 20 / 37 / 19 |
| 2 | B, 926318e (statahead) | warm | 8.3 | 107 (~0/s) | 0 |
| 3 | A | warm | 4.3 | 10 | 0 |
| 4 | B | warm | 8.4 | 48 | 0 |

- The gutenberg scan IS the ARC. Cold, it is ~1,150 s of metadata misses
  at the disks' queue depth 1. Warm, it is 4–8 s with no disk read.
  Today's 862 / 1,820 / 2,179 s passes were cold ones: the metadata was
  evicted between passes. The ARC is held at no_grow by
  `zfs_arc_sys_free` 14 GiB, at ~6.5–10.4 GB of a 16 GiB c_max.
- Statahead is not judged. The only cold pass was A. Warm, B costs
  +4 s, its 16 threads' overhead with nothing to wait for. A cold B pass
  comes only after the metadata is evicted again. Dropping the ARC by
  hand means `zpool export`, which is not done live.
- So 926318ef stays unmerged until the ARC question below is answered. If
  the metadata is kept resident, every pass is warm and statahead only
  costs: it is closed. If not, the next naturally cold B pass judges it.

**CORRECTION (2026-12-10).** 926318ef was never "unmerged". Main has
carried it since d5bd2d62 (2026-12-09 14:12Z), whose second parent it is.
That merge reads "Merge remote-tracking branch 'origin/main'", so main had
been fast-forwarded to it minutes earlier. The live worker runs it: 16
gutenberg statahead threads in its main process at 03:50Z.
- Passes 1 and 3 above were A builds, run by hand. Every pass the worker
  has made since that deploy is B.
- So the passes after a gap in the ZFS row below (194–303 s) ARE the
  naturally cold B passes that judge it.
- The judgement needs each pass's demand_metadata misses (owed). Cold A
  paid ~6.7 ms a miss at queue depth 1 (1,148.6 s / 170,275):
  - a B pass whose misses × 6.7 ms is well above its seconds shows
    statahead's gain;
  - one whose misses × 6.7 ms is near its seconds shows none, and
    926318ef is reverted.

## 2026-12-09 — a pass's parse pool starts a child only where the container holds one more

**BEFORE** (München, the wikidata retry, a 16 GiB container, pack build
family=event/range=13, shard 12):
- the container's memory.current, from memwatch: 14.34 GiB at 17:58Z,
  14.59 at 18:09, 15.38 at 18:18, 15.57 at 18:20:27;
- twelve parse children at ~0.95–1.03 GB each, ~12 GB together, beside
  the main process and the part writers;
- 18:20:32Z: the kernel killed pid 225026, `louise-write` (a part
  writer), at 2.41 GB anon. The pass exited 1, not 137, and
  supervise-pass relaunched it at 18:21:34Z. München stopped it at 18:29Z.

**THE CAUSE**, from these numbers and the code:
1. `compute_pages` (records and pack builds, `hold check`, origin-line)
   started children up to the CPU quota with no memory admission.
   `compute()` admits each part (`_measured_room`), but the page stream
   did not;
2. a part writer held its part twice. It expanded every shipped batch
   into one list, then framed it. Measured on a synthetic 477 MiB part:
   +1,004 MiB, 2.10× its bytes. A ~1.1 GB part therefore reaches the
   2.41 GB the kernel killed;
3. the writer's BrokenProcessPool was not read as a memory kill, so the
   exit code was 1 and the supervisor relaunched the pass.

**THE CHANGE.** The scheduling change in this deploy is one thing: the
gate on the page stream (`parallel._room_for_a_child`). It is München's
formula, children = min(cores, room / child RSS), taken one child at a
time. A new child is started only when every live child is busy and
`_measured_room` holds one more at a child's weight, plus what the young
children will still grow by:
- a child is young until it has run 30 s of CPU. A fresh child weighs
  ~50 MB, so at a pass's start the working set alone would have let all
  twelve start. Each young child counts at the weight;
- the weight is the largest VmHWM of a mature child, and 1.1 GiB
  (UNDECLARED_PART_PEAK_BYTES) before one is mature. A pass whose
  children stay light learns it and starts them all.
It says once per (alive, max) when it holds back. For München's 16 GiB:
(13.6 GiB admitted − ~3 GiB main and writers) / 1.1 GiB ≈ 9 children at
the start, against 12. The two other changes ride
in the same commit and change no order of work:
- the writer streams its lines, one expanded batch at a time
  (byte-identical: the same sha256 on the synthetic part; +86 MiB,
  0.18× raw);
- the hold. Any rise of the cgroup's `oom_kill` during a pass holds it,
  whatever it exits with (supervise-pass watches memory.events every
  0.5 s). The app also returns 137 when a pool broke and `oom_kill`
  rose (`louise._memory_kill_of`, `build.writer_answer`).

**THE SCENARIO.** Owed: the node's mode and what else ran during the
retry.

**AFTER.** Owed, for the wikidata retry once released:
- the children count the stream settles at, and any "the room holds no
  other" line;
- mem.log's highest sample against 15.57 GiB;
- a part writer's top RSS against 2.41 GB;
- records/s or entities/s against the retry's run before 18:20Z, so the
  cost of fewer children shows.

**AFTER** (München, 2026-12-10, from the logs that exist;
`/root/measure/wd-after/answer.txt`). The retry never ran as a pass:
the worker's update keeper held wikidata's update lock from 21:49Z and
ran the same records and pack build in its own child. This is that run.
- **The build finished.** The records step's last run went from
  23:33:11Z to 03:42:34Z at 5,106 records/s. That is 3,627/s of wall
  time from its first start at 21:51:33Z, because two earlier runs were
  stopped, at 22:10Z and 23:24Z, with 0 shards. It wrote 76,397,386
  records in 4,027 parts; the pack wrote 196 slices and 77,775,081
  chunks. This is the build that was killed at 18:20Z.
- **"The room holds no other"**: 3 lines, all from wikidata's pool, at
  23:34:33Z (5 of 8 children), 23:35:31Z (6 of 8) and 23:35:34Z (7 of 8;
  working set 16.7 of 20.4 GiB admitted). The pool's own lines never pass
  7 of 8, in a 24 GiB container.
- **Highest memory: not recorded for this build.** The guard's 5 s
  samples survive only from 03:58:14Z. The night's highest, 24.00 GiB at
  04:07:57Z, is the snapshot step's kill in the next row.
- **A part writer's RSS: not recorded.** No `louise-write` ran in the
  window that survives.
- **The rate before 18:20Z**, to compare with: not in hand.
- A gap for the next row: the memory record (9d0e5be) follows passes run
  by `supervise-pass.sh`. A pass the keeper runs in a child of the worker
  has no record of its own.

## 2026-12-09 — ZFS keeps 6 GiB free, not 14 (`zfs_arc_sys_free`; the operator's "B")

**BEFORE** (München, scanrows2, in the statahead row above):
- gutenberg's scan is the ARC: cold 1,148.6 s at 147 demand_metadata
  misses/s, disks at 38 / 20 / 37 / 19 r/s; warm 4.3–8.4 s, no disk read;
- today's passes, 862 / 1,820 / 2,179 s, were cold ones;
- the ARC was at no_grow, 6.5–10.4 GB of its 16 GiB c_max, held there
  by `zfs_arc_sys_free` 14 GiB.

**THE SCENARIO.** The host's 61 GiB; the ARC capped at 16 GiB
(`zfs_arc_max`). No model's YAML sets a park reserve, so the engine's
default of 2 GiB applies. That is under 6 GiB, as parking-step-2.md §15
requires.

**THE CHANGE.** `zfs_arc_sys_free` 15,032,385,536 → 6,442,450,944 B,
live and in TrueNAS's POSTINIT command id 7 (node-runbook.md §1). One
change, alone. The operator, 2026-12-09, choosing "B" from:
- A, the status quo;
- B, 6 GiB;
- C, metadata preferred at 14 GiB.
It also does, at 6 GiB rather than 4, what their 11-27 "1" had planned
after the park acceptance and never applied.

**APPLIED** (München, 2026-12-09):
- POSTINIT id 7 changed and read back; live value 6442450944.
- At that moment: ARC 6.89 GB, c 7.04 GB, arc_no_grow 0 (1 before),
  memory_available 10.4 GB.
- The containers' caps add up to ~106 GB, against 61 GB of RAM, with or
  without the change. They were never a bound on the sum. Use is the
  bound: today's host peak was ~46 GB, so at such a peak the ARC shrinks
  to about 61 − 46 − 6 ≈ 9 GB, and grows back to its 16 GiB cap after.
- The day's log: `/root/measure/arc-day/`, every 5 min (ARC size and c,
  no_grow, MemAvailable, demand-metadata misses/s, gutenberg
  discovery-done lines, any host oom-kill outside a container's cgroup).

**AFTER.** Owed:
- the next two gutenberg passes after a gap: seconds, and
  demand_metadata misses/s, against 1,148.6 s and 147/s;
- a day of the ARC's size, and of the host's lowest MemAvailable;
- any oom-kill outside a container's own cap (`journalctl -k`);
- R1 of the paced-park acceptance again on `qual-bge-m3-paced` and
  `-nores` (parking-step-2.md §15.1), judged on `park_http`'s result.
Back to 14 GiB if host memory pressure shows. If the passes are warm,
statahead (926318ef) is closed unmerged.

**AFTER, IN PART** (München, 2026-12-10, `/root/measure/arc-day/`):
- **Host memory held.** Lowest MemAvailable was 9,731 MiB (2026-12-09
  21:42Z), then 10,188 MiB (04:07Z). One OOM kill, the worker's own
  cgroup at its cap (constraint MEMCG, next row): none on the host.
  6 GiB stays.
- **gutenberg's discovery after the gaps**: 272.9 s (22:53Z), 275.4 s
  (00:23Z), 194.0 s (00:31Z), 303.2 s (04:58Z, gutenberg-nemo).
  - That is ~4× under the cold 1,148.6 s, and far over the warm 4–8 s,
    so the metadata is partly evicted between passes.
  - These are B passes: statahead is live (its row's CORRECTION).
- **Misses per pass, NOT judged** (München, arc.log). arc.log samples
  node-wide misses/s every 5 min; each pass took the nearest samples ×
  its seconds, × 6.7 ms:

  | pass | seconds | misses/s | misses | × 6.7 ms |
  |---|---|---|---|---|
  | 21:53Z gutenberg-nemo | 272.9 | ~367 | ~100 k | ≈ 670 s |
  | 23:20Z gutenberg | 275.4 | ~730 | ~200 k | ≈ 1,350 s |
  | 23:28Z gutenberg | 194.0 | 918 | ~178 k | ≈ 1,190 s |
  | 03:55Z gutenberg-nemo | 303.2 | 202 (one sample) | ~61 k | ≈ 410 s |

  - The products are 1.4–6× the seconds, which would say statahead helps.
  - But the counts are the whole node's, every pool's. The SSD pools'
    misses cost ~0.1 ms, not 6.7, and any other scanner's misses
    INFLATE the product, so the caveat overstates the gain.
  - What would judge it is the tank's own disks: one `zpool iostat -v
    tank 5` during the next gutenberg pass after a gap. Above ~60 reads/s
    per disk is the deeper queue statahead makes; ~60 or less, it gains
    nothing and is reverted.
  - It stays live meanwhile: it is the status quo, and a warm pass costs
    +4 s with it.
- **Owed:**
  - that iostat reading;
  - R1 of the park acceptance, queued behind the voice swap.

## 2026-12-10 — the wikidata update's snapshot step, killed for memory (04:08Z)

**BEFORE** (München, `/root/measure/wd-after/answer.txt`; the guard's 5 s
samples from 03:58:14Z, a 1 s trace 04:05–04:08Z, the process list at
the kill):
- the worker's cgroup reached its cap: 24.00 GiB at 04:07:57Z
  (limit 24,576 MiB; memory.peak 24.00). It was 21.36 GiB at 03:58Z.
- At the kill, that was about 24 GiB from three parts:
  - **the update child, 7.26 GiB anon.** It was in step `snapshot`
    (`hold collection update wikidata`), silent since the records step
    ended at 03:42:34Z. It grew 2.45 → 3.48 → 6.17 GiB from 03:58Z to
    04:08Z, and the kernel killed it at 04:08:12Z;
  - **8 parse children, 9,344 MiB** (1,098–1,209 MiB each), all parsing
    WIKIPEDIA in the worker's own pool;
  - **the worker's main process, 7.49 GiB.** It grew 2.8 GiB in
    21:50–22:01Z, then stayed flat at 7.0–7.75 GiB for 6 h. At 03:55:59Z:
    Python heap in use 2.86 GiB, free but held 0.86, arena 3.49; 11.9 M
    blocks; Arrow 0. About 4.2 GiB of anon lies outside the Python heap
    and is not broken down. Its threads did no update work: embedding for
    9 collections, gutenberg's statahead, gutenberg-nemo's coalesce, two
    scans, eurlex5's acquisition.
- The guard wrote "the parse budget reserved 0 MiB".
- update.json reads `"step": "snapshot"` with `failure` null, so the
  keeper would rerun snapshot at its next beat. München paused wikidata
  by hand.

**THE CAUSE**, from these numbers and the code:
1. **D1, a memory kill relaunched.** `worker_maintain._update_beat` logs "update
   exit -9" and records nothing. That breaks the OOM rule, which
   `supervise-pass.sh` keeps since 594b897; the hand pause is the only
   hold.
2. **D2, the delta grows with the corpus.** `snapshot._later_delta`
   decodes every changed part of BOTH snapshots in the pool. It gathers
   them in the update child as (uid, 16-byte hash) Arrow tables, ~45 B a
   row by its own docstring. Then it runs one full outer hash join over
   both sides. Wikidata changes nearly every part a month: ~2 × 76 M rows
   before the join's own hash table. The peak scales with the corpus,
   which breaks "a cost scales with the work available".
3. **D3, the child's memory in no budget.** The update child is its own
   process. The worker's parse budget never counts it, and the pool gate
   (`_room_for_a_child`) sees it only as working set at the moment it
   admits a child. The 8 wikipedia children were admitted while the child
   held ~2.5 GiB; it then grew by ~4.8 GiB.
4. **D4, nineteen minutes silent.** The step says nothing between its
   start and its end.
5. **Not this kill's cause, a lead:** main's 7.5 GiB, of which ~4.2 GiB
   lies outside the Python heap with no breakdown (MALLOC_ARENA_MAX is 2
   in the worker).

**THE CHANGE.** Owed, by the bug session, read here before any merge:
- **D1**: a SIGKILL of the update child, or a rise of the cgroup's
  `oom_kill` during it, writes the pass as held for memory in
  update.json. That is none of the 3 ordinary tries, and it is released
  only by `deploy/release-oom.sh` naming the cause or a diagnostic.
- **D2**: the delta is bounded by a bucket, not by the corpus. One named
  way is a Grace hash join: both sides partitioned by hash(uid) into
  buckets in derived scratch, each bucket pair joined in the pool.
  - The parts' id ranges are no partition: they overlap across slices
    (`Snapshot.shards_of`).
  - The snapshot's bytes stay identical (09): the old and new paths give
    the same snapshot hash on a fixture.
- **D3**: the step states its peak, measured per bucket and per changed
  uid. The keeper reserves that peak in the worker's parse budget for the
  child's whole life.
  - The delta lists (added, changed, gone) are counted before they are
    built, and reserved; or they are streamed into the snapshot file with
    byte-identical output.
  - The keeper's child gets the memory record a `supervise-pass.sh` pass
    has.
- **D4**: progress at least every 60 s: buckets joined of the total, and
  the child's RSS.
- **A diagnostic for main**: one `/proc/<main>/smaps` read by region at
  its plateau (glibc heap, anonymous maps by size), so the 4.2 GiB is
  named.

**AFTER.** Owed, for wikidata's next update:
- the snapshot step's peak RSS against the 7.26 GiB killed, and its
  seconds;
- the cgroup's highest sample;
- the snapshot hash, compared with the old path's on the same records;
- the step's progress lines.

## 2026-12-11 — the picture slice (4c, #1325) and the reindex peers' width (f9620297)

**What changed.**
- **4c** (#1325, live in deploy-4d3c7a8 at 20:42:45Z). An origin-only
  collection's picture fetch runs as a slice of the acquisition thread.
  - The slice lasts `_figure_slice_s`: at least 60 s, at most the discover
    interval less 120 s, and 1,800 s where there is no interval.
  - An asked acquisition pre-empts it (`_preempt_figure_slice`, under
    `_acquire_lock`).
  - No round-loop stage, selection or pool changed.
- **f9620297** (live 17:10Z).
  - `_fts_peers` reads the width the sizer gives the selection (0.1 s a
    probe), not the static 200,000.
  - schedule-report judges a windowed row per row ("sized: ~N rows a round
    at 100 ms"). It is BAD only below `_REINDEX_WINDOW_MIN`.

**BEFORE** (München, query mode, 0f36e25, `--queries`).
- "fts reindex window (default width)" read BAD:

  | collection | ms |
  |---|---|
  | eurlex5 | 3,771.8 |
  | gutenberg-nemo | 1,337.5 |
  | gutenberg | 1,513.4 |
  | legi_f | 4,756.8 |

  That was not the worker's cost. The tool timed the static 200k width,
  while the worker sizes it to 0.1 s. Fixed in the tool.
- "fts reindex peers", 102–584 ms, was real: the peers read the static
  width. Fixed in the worker.
- The run's 240 s bound ran out: the 200k probes alone cost up to ~5.3 s a
  collection.

**AFTER for 4c** (München, query mode, acquire-only, `--rates --pool`,
120 s, one run before the deploy and one after;
/root/measure/schedule-report-{before,after}-4c-rates.txt on the node).
- Every rdf/fts/embed rate was 0.0 on both sides.
- The pool was identical: 7 processes, 0 failures, 0 slots in flight.
- remaining moved only where embedding ran between the two windows:
  - gutenberg-nemo 59,481 → 59,360;
  - wikipedia 26,784,906 → 26,658,093;
  - the others did not move.
- **What it judges:** nothing regressed in the pool. It does not measure
  the slice: no stage ran (acquire-only), and the reading names no picture
  pass.
- **Owed once a picture tick is set:** the pass lines (pictures/s, the
  slice's seconds), and the time from an asked fetch to the slice's
  pre-emption.
- The first AFTER run gave no output at its 240 s bound, just after the swap
  (cold caches); a rerun with a 420 s bound finished in ~125 s. The tool
  prints nothing until it ends, so a run cut at its bound loses what it had
  measured.

**AFTER for f9620297.** Owed: `schedule-report --queries eurlex5
gutenberg-nemo gutenberg legi_f` with a 420 s bound. Expected:
- the window rows read "sized";
- the peers row stays at ~100 ms or less a collection.

**AFTER for f9620297** (München, live 4d3c7a8, acquire-only, `--queries`;
/root/measure/schedule-report-after-f962029-queries{,-2}.txt). Every row
ok, none BAD.

| collection | docs | reindex window at 200k | sized at 100 ms | peers at 200k | peers sized at 100 ms |
|---|---|---|---|---|---|
| gutenberg-nemo | 79,866 | 218.7 ms | ~36,520 rows | 57.5 ms (whole collection) | — |
| gutenberg | 79,866 | 606.5 ms | ~13,167 | 56.2 ms | — |
| eurlex5-nemo-1024 | 933,268 | 2,431 ms | ~8,226 | 161.6 ms | ~123,747 |
| legi_f-nemo-1024 | 2,398,417 | 2,581 ms | ~7,747 | 149.7 ms | ~133,557 |

- The peers row is timed at the tool's static width (200k rows, or the
  whole collection), not at the worker's. The worker reads the peers at the
  width it sizes the window to:
  - eurlex5: ~8.2k rows, ≈ 161.6 × 8,226 / 200,000 ≈ 6.6 ms a round;
  - legi_f: ≈ 5.8 ms a round.

  Before, they read the static 200k: 102–584 ms a round.
- `--queries eurlex5 legi_f` printed nothing: every section skipped a
  name it could not find. The tool now refuses a name that is no
  collection, and says which held names contain it.

## 2026-12-12 — the Met's snapshots by the update pass's live chain (met-snapshots)

**What changed.** No round-loop stage, selection, pool or batch changed. The
update pass (app/hold/update.py, run by the worker's `_update_keeper` and
`_update_beat`) gains a second chain for an origin that replaces records in
place, dates each by its last change and declares an update (the Met, the
Louvre: `cutoff_hold.subject`):
- **due → records → snapshot**, inside the night window as every update
  step (`UPDATE_HOURS` 00:00–06:00, beat 300 s, re-check 3,600 s), the
  collection paused for the locked steps, as today;
- the target (`live_target`): the period that closed, once, else the next
  within-period snapshot `P.NN` 7 days after the last one was made
  (`WITHIN_EVERY`);
- a within build whose part set equals the newest snapshot's is not made
  ("nothing changed"); a period whose build meets a record past its cutoff
  (`PastCutoff`) is recorded MISSED, staging cleared, and not asked again;
- the FETCH HOLD (app/acquire/cutoff_hold.py): from a period's cutoff until
  its snapshot is held, the fetch defers (`CutoffHold`, a deferral, retried
  every 1,800 s), bounded at 7 days.

**BEFORE.**
- Met snapshots were made by hand; none applied a cutoff (the build kept
  whatever the corpus held when it ran).
- Met records build: ~13 min per 10k records, ≈ 10.9 h for ~503k (before
  #1154/#1157, whose AFTER is still owed, #111).
- The Met's cutoff is 00:00 America/New_York = 06:00 node time: the END of
  the night window, so a period's build starts the next night at the
  earliest and may need several (hence the 7-day hold bound).
- The Met re-stamps records nightly: the CSV of 12-06 against 12-07 changed
  2,846 rows, 2,048 (72 %) in "Metadata Date" alone. A within snapshot will
  rarely find nothing changed.

**Scenario owed with the AFTER.** Node mode and what else ran in the window;
how many Met records the fetch landed since the last snapshot.

**AFTER owed** (the first live pass after deploy, from the worker log):
- the records and snapshot step durations (`update` lines), with how many
  parts the build carried versus rebuilt;
- the hold: the `CutoffHold` line's first and last time, cutoff → snapshot
  held;
- whether the first period was made or MISSED, and the first within
  snapshot's "made, N records changed" or "not made" line.


## 2026-12-15 — a person's search holds the model pass (search-holds-pass)

**What changed.** No round-loop stage, selection, pool or batch changed. The
model pass (app/hold/model_pass.py) and the step-sisters' read stage
(app/hold/read_stage.py, its read gate's `cancelled`) read
`dispatch.question_held` instead of `dispatch.interactive_active`:
- held while the node's claim holds (a model call running, an Ask question's
  five-minute linger) — as before;
- AND while any process's `search_held:<pid>@<ns>` row is ahead of now: a
  search (`dispatch.searching`, every `query_service.run_search`) writes it
  QUESTION_LINGER_S (300 s) ahead at its start and again at its end; not a
  harness's search, not one made ahead, never a keeper's warm.
The claim's readers (`claims`, `interactive_active`, `live_anywhere`) do not
read the new rows: corpus embedding, the GPU governor and the mode switch
behave as before (operator, 2026-10-25: corpus fills a query's gaps).

**BEFORE** (München, 2026-12-15, 14:09–14:13Z and 15:12 CET, the worker log
and LocalAI's):
- 3 of 4 reranks of a Gutenberg search missed their 13.76 s budget; every
  miss fell in a 35B describer (re)load, LocalAI's rerank answering 500 while
  "A load waited for the device's other models to be idle";
- the two step-sisters (met-described, louvre-described) alternated read
  gates: gates given up for a question after 88 s, 74 s and 40 s; cold
  starts 85.1, 67.6, 37.1 and 38.0 s; each load evicted MADLAD and
  rerank-medcpt;
- 15:12:25 both sisters stood aside; 15:12:30, between the search's model
  calls, louvre-described began her gate.

**Scenario owed with the AFTER.** Node mode; which step-sisters had figures
to read; how many API searches in the window and from whom.

**AFTER owed** (the first API search after deploy):
- the reranker's time per list and whether any list kept its fused order
  (`rerank_withheld`);
- no `read gate begins` line between a search's start and 300 s after its
  end; the pass's `stands aside: a person's question or search` lines in
  that window, then its next gate or reading after it;
- any 35B load (`cold start`) in the window: none expected.

## 2026-12-18 — a seeded snapshot's checks from what is already proved (sister-check-reuse, #89)

**What changed.** No round-loop stage, selection, pool or batch changed.
What a check of a SEEDED snapshot (`hold snapshot create --shards-from`, a
re-creation's carry) computes, and what the scheduled plan's FIRST run of a
snapshot runs (03 §3.4, amended 2026-12-18; app/hold/seeded_checks.py):
- `roots` reads no part whose listed root the seed hashed a moment ago
  (`seed._copy` already hashes every part, copied or present); relations
  parts and parts the seed did not hash are read;
- `records`, `chunks`, `records-vs-origin` are carried from this key's own
  PASS of the source snapshot when its seed draws the same parts from the
  new snapshot, each equal and hashed by the seed, and the source still
  holds that snapshot — the attestation by-the-book would write with that
  seed, image and time;
- the scheduler passes `hold check --keep-attested` on a snapshot's first
  run only: a check this key attested PASS of that very snapshot within one
  cadence is kept, not run. Every later run runs the whole plan.

**BEFORE** (München, 2026-12-18, SHARDs on tank; the plan after a seed):

| collection | roots | chunks | other |
|---|---|---|---|
| gutenberg-nemo.next | 1,643 parts, 250 s | 83 parts, 9 s | |
| eurlex5-nemo-1024 | 26,177 parts, 96 s | 1,309 parts, 734 s | records-vs-origin 12,126 s |
| normattiva-nemo-1024 | 7,461 parts, 28 s | 374 parts, 282 s | |

Expected AFTER, from those rows: the seed's own roots instead of 250 / 96 /
28 s; chunks 9 / 734 / 282 s carried where this key's source attestation
names a seed drawing the same parts (a reproduced claim, or a sample drawn
over a source with other parts, is not carried and runs in the plan);
records-vs-origin 12,126 s on eurlex5-nemo-1024 carried when EUR-Lex5's
PASS is this key's and within its cadence.

**Scenario owed with the AFTER.** Node mode; which source attestations
existed (check, seed or none, age); the SHARD's filesystem.

**AFTER owed** (the next seed or re-creation, then its first scheduled run):
- the `[seeded checks] <c>: roots …` line and its seconds; each `PASS
  carried` / `not carried — <why>` line;
- the first scheduled run's log line "its first run: what this peer
  attested of it is kept" and its report's `kept:` lines, with the run's
  seconds against the rows above;
- `hold collection show`: out of quarantine at the seed's end where chunks
  was carried.

## 2026-12-18 — the update by cadence reads the collection's own switches (update-heeds-freeze)

**What changed.** No stage, batch, pool or order. Which collections the
update keeper (`worker_maintain._update_beat`) takes, and when it ends a pass:
- a FROZEN collection gets no pass (07 §7.3: "only its updates stop"); said
  once a freeze; a pause of the keeper's left on it is given back;
- while a pass runs, the child's stop (polled every 1 s) also asks whether
  the collection was frozen, paused by anyone but the keeper, or had its
  file turn acquisition off — the pass then ends at its unit (SIGTERM, exit
  130, the marker keeps the step), as at the night's end.

Before, the keeper read the freeze nowhere, and the other two only where a
pass starts.

**Cost, measured** (this container, a node store of two keys): the poll's
two reads are 202 µs (`frozen_collections`) and 128 µs (`pause_of`) — 0.33
ms a second while a pass runs, beside the 202 µs `worker_state` it already
read. Per beat: one `frozen_collections` read for each collection that has
a step to run.

**Scenario owed with the AFTER.** Which collections are frozen and whether
any has an update due; the node mode and the night window.

**AFTER owed** (München, the first night after the deploy): for a frozen
collection with an update due, one line `<c>: frozen — its update (…) waits
for louise node unfreeze <c>` and no `update pass` line; for every other
collection the `update pass` / `update exit` lines as before. Nothing else
of the round loop should move.


## 2026-12-18 — the intake from peers and a deposit's sources read the collection's switches while they run (fetchers-heed-switches)

**What changed.** No stage, batch, pool or order. When two of the node's own
fetchers END, for one collection:
- THE INTAKE FROM PEERS (`share/transport.beat`, `share/accept.beat`,
  `from_digests`, `newer_from_digests`). The node's mode, the collection's
  pause and its freeze were read once, at the beat's start, and in flight
  only the process's stop. The worker now hands the intake one stop per
  collection (`worker._intake_stop`: the list of its own fetch, without
  `acquire_enabled`, which is of the origin): a member's fetch and a
  bundle's end at their unit, the bundles still to come wait unacted, the
  other collections keep their turn. A collection's retirement waits,
  inside its own bound, for the unit the intake is in
  (`transport.wait_out`) before its lock goes.
- A DEPOSIT'S SUBSCRIBED SOURCES (`hold/sources.tick`). Only the node's
  mode was read, once a tick, and the worker's stop not at all between two
  sources. Now before each source: the stop, the mode, the collection's
  pause and its freeze. A frozen collection is not refreshed; a source
  never fetched is the `source add` a person typed and is fetched.

**Cost, measured** (this container, a node store of four keys): the
intake's check is 2.1 µs a collection and a bundle (five events), `working`
1.4 µs a unit, the retirement's wait 0.5 µs with nothing at work. A due
source costs 0.64 ms more (the mode 0.27, the pauses 0.18, the freezes
0.19), beside a fetch over the network.

**Scenario owed with the AFTER.** Which collections take members or bundles
in, which are deposits with sources, and what is paused or frozen.

**AFTER owed** (München, at the first pause or freeze of a collection that
is taking something in): `[<c>] share: paused, frozen or the node's mode
changed while its members were being fetched: the fetch ended at its unit`
where members were in flight; no `share:` line of an accepted bundle for it
after the pause answered; `[info:sources] <c>: paused: …` or `frozen: …`
once for a deposit with due sources. Nothing else of the round loop should
move, and `node pause <c>` should answer as fast as before (the intake's
unit is waited for inside the retirement's own 60 s).


## 2026-12-18 — a question's history fetch and a deposit's sources end at their collection's retirement, and are waited for (fetchers-heed-retirement)

**What changed.** No stage, batch, pool or order. Two more of the node's
own fetchers END for a collection that leaves, and the retirement waits for
three instead of one:
- HISTORY ON REQUEST (`ask/history.fetch`, `serve`, `_log`). It read the
  worker's stop alone. The worker now hands each request one stop per
  collection (`worker._history_stop`: the process's, the node's mode, the
  collection's own pause, its retirement — not its freeze, not
  `acquire_enabled`, which stay a rule nobody wrote), asked before each
  version, before the log line and before the registration.
- A DEPOSIT'S SOURCES (`hold/sources.held`): before each source, whether the
  collection is still held (`collections.by_name`).
- THE RETIREMENT'S WAIT (`worker.retire_collection`) is for everything
  registered in `app/store/at_work.py` — the intake's unit, a question's version,
  a source's refresh — once, inside its own 60 s, and it names what is still
  at work. Each registers its unit BEFORE it asks its stop.
- THE INTAKE's fetching units ask once at work (`transport.unit`); its
  withdrawal and expiry steps are not begun for a collection paused or
  retired meanwhile (`transport.left`), and still are for a frozen one.

**Cost, measured** (this container): a unit registered and released 1.44 µs,
the retirement's wait 0.51 µs with nothing at work, `at_work.at` 0.46 µs.
A question's version costs one registration and five events more. A due
source costs one `collections.by_name` more — the call its own write
(`deposit._collection`) already makes once: 7.8 µs here with no collection
held, NOT MEASURED on the node's list. THE ONE WAIT THAT IS NEW: a
collection paused while one of its sources is being refreshed holds the
round loop until that source ends, inside the retirement's 60 s as its own
threads always did — before, nothing waited and the refresh landed after
the pause had answered.

**Scenario owed with the AFTER.** A deposit with due sources, or EUR-Lex
with a history question in flight, and a pause or a forget of it.

**AFTER owed** (München, at the first such pause or forget): no
`[warn:sources] <c>: <url>: DepositError: no collection … is held` after a
forget, and `[info:sources] <c>: no longer held here` once instead; a
question's answer naming `refused … was paused or retired on this node` for
the versions not fetched; no `<root>/<c>/` standing after a forget; `node
pause <c>` answering as fast as before unless a source's refresh or a
version is in flight, then within that unit (a version: 20 s at most), and
`[warn:worker] <c>: … is still in a unit after the retirement's bound`
only for a source's refresh longer than the bound (a clone).

## 2026-12-18 — the p2p embed window is two job batches, a swept part replaced at once (p2p-job-batch)

**Operator**: "IT IS A FUCKING JOB BATCH"; "Agree on 2 10 minutes job
batches, then after the first batch is done request another batch so that
when one batch ends you have more material to process while requesting a
new batch"; "This also ensures that if a node goes offline the timeouts are
more effective".

**Before** (gutenberg-nemo under `p2p`, the node, 2026-12-18 22:51–23:21
CET): 10,692 chunks in 30 min, the encoder busy 974 s of 1,800, 12 idle
rounds, 1–10 books per burst, gaps up to 3 min — against 55–62k chunks/h in
the steady hours 04:00–10:00Z. Cause: the window was 2 parts (`JOBS`); a
part stays open until its bundle is accepted (the publish pass, every 15
min), so the window held parts already embedded here, the walk found
nothing, idled `_BACKFILL_CURSOR_TTL_S` (120 s), and every accepted bundle
reset the window to the head of the order — the same done parts.

**Change** (`app/share/leading.py`, `app/node/worker.py`):
- the window admits parts of `job_order` until their REAL work reaches
  `BATCHES` (2) × `BATCH_S` (600 s) at this peer's benchmark, never fewer
  than `JOBS`; a part's real work is its snapshot tokens (chunks × ctx, an
  upper bound) × the measured fill (`_fill`: a bounded sample of embedded
  documents, tokens per chunk / ctx, read once an hour) — 745 / 8,191 for
  gutenberg-nemo, the bound alone was 11× too much;
- a sweep of `_lead_walk` that keeps no row of a part admitted for the
  whole sweep drains it (`sweep_ended`): it leaves the order until the hour
  or the snapshot changes, and the next part enters while the other batch
  is still embedding; a whole window drained moves on at once
  (`next_batch`, the cursor dropped, no idle TTL).

**Cost**: one set add per kept row; one `LIMIT 2000` read an hour per
collection; no new per-round query. **After**: to measure — gutenberg-nemo
chunks/h over the first full hour after the deploy, and the count of
"embedding idle" lines.

## 2026-12-18 — p2p: no idle while a candidate exists (p2p-no-idle)

**Operator**: "The performance of local vs p2p embedding must be the same";
"in p2p embedding there must be no idle slowdowns due to not having a job
ready". After p2p-job-batch one idle remained: this peer's order exhausted
(its parts drained, bundles not yet accepted) while candidates wait in parts
another live peer leads — Perugia live but its gutenberg paused since 20:32Z,
so those parts move at no one's pace. Now, when `next_batch` cannot move the
view, `_backfill_rows` takes the head of the candidates unfiltered (the plain
walk's index prefix, `LIMIT`): a part embedded twice costs less than an idle
card, and the first bundle accepted closes it. **Cost**: one bounded page
read per round in that state, as under `all`. **After**: with
p2p-job-batch — gutenberg-nemo chunks/h under p2p against an hour under
`all`, and zero "embedding idle" lines while candidates remain.

## 2026-12-19 — p2p: every round filled to its limit (p2p-fill-round)

**Before** (7506fd9 live, gutenberg-nemo, 00:00–00:02 CET): the card 25 %
busy (`gpu_busy.py`, xe fdinfo); rounds of 1–4 documents; "no document waits
for embedding" while 31,125 documents were through rdf and fts, unembedded,
retries 0. Two causes: `_lead_walk` returned at the FIRST page holding a
kept row (one of 512 → one document a round), and the unfiltered top-up of
p2p-no-idle ran only when `next_batch` could not move the view — a round
that drained the window embedded nothing. **Change**: the walk fills to
`limit` within its deadline; a round short of `limit` is topped up from the
head of the candidates, another peer's parts included, after this peer's own.
Spec amendment named: 04 §4.5's "left to it" now reads "left to it unless
this peer would otherwise wait" (operator, 2026-12-18). **After**: to
measure with the GPU busy share and chunks/h.

## 2026-12-18 — a question's history fetch and a deposit's sources end at their collection's retirement, and are waited for (fetchers-heed-retirement)

**What changed.** No stage, batch, pool or order. Two more of the node's
own fetchers END for a collection that leaves, and the retirement waits for
three instead of one:
- HISTORY ON REQUEST (`ask/history.fetch`, `serve`, `_log`). It read the
  worker's stop alone. The worker now hands each request one stop per
  collection (`worker._history_stop`: the process's, the node's mode, the
  collection's own pause, its retirement — not its freeze, not
  `acquire_enabled`, which stay a rule nobody wrote), asked before each
  version, before the log line and before the registration.
- A DEPOSIT'S SOURCES (`hold/sources.held`): before each source, whether the
  collection is still held (`collections.by_name`).
- THE RETIREMENT'S WAIT (`worker.retire_collection`) is for everything
  registered in `app/store/at_work.py` — the intake's unit, a question's version,
  a source's refresh — once, inside its own 60 s, and it names what is still
  at work. Each registers its unit BEFORE it asks its stop.
- THE INTAKE's fetching units ask once at work (`transport.unit`); its
  withdrawal and expiry steps are not begun for a collection paused or
  retired meanwhile (`transport.left`), and still are for a frozen one.

**Cost, measured** (this container): a unit registered and released 1.44 µs,
the retirement's wait 0.51 µs with nothing at work, `at_work.at` 0.46 µs.
A question's version costs one registration and five events more. A due
source costs one `collections.by_name` more — the call its own write
(`deposit._collection`) already makes once: 7.8 µs here with no collection
held, NOT MEASURED on the node's list. THE ONE WAIT THAT IS NEW: a
collection paused while one of its sources is being refreshed holds the
round loop until that source ends, inside the retirement's 60 s as its own
threads always did — before, nothing waited and the refresh landed after
the pause had answered.

**Scenario owed with the AFTER.** A deposit with due sources, or EUR-Lex
with a history question in flight, and a pause or a forget of it.

**AFTER owed** (München, at the first such pause or forget): no
`[warn:sources] <c>: <url>: DepositError: no collection … is held` after a
forget, and `[info:sources] <c>: no longer held here` once instead; a
question's answer naming `refused … was paused or retired on this node` for
the versions not fetched; no `<root>/<c>/` standing after a forget; `node
pause <c>` answering as fast as before unless a source's refresh or a
version is in flight, then within that unit (a version: 20 s at most), and
`[warn:worker] <c>: … is still in a unit after the retirement's bound`
only for a source's refresh longer than the bound (a clone).


## 2026-12-19 — the unjoined threads take a unit, a kept connection follows its file (only-a-maker-makes-the-folder)

**What changed.** No stage, batch, pool or order. Who may write a
collection's folder, and when a thread lets go of one:
- THE UNJOINED WRITERS (index maintainer, publisher, settling of runs, the
  two fetches asked again, the model pass) register a unit and then ask
  whether the node holds the collection; not held, that collection is
  skipped for the cycle and nothing of it is opened.
- THE RETIREMENT (`worker.retire_collection`) takes the name out of the
  round first, waits for what is registered inside its 60 s, then releases
  the write lock; a forget run by the worker keeps it until the folder is
  gone.
- THE ROUND (`_sync_collections`) asks of each collection whether its
  manifest FILE is the one its connection opened; where it is not, the
  collection leaves and joins again by the add path, retired first where
  the node held it. The stats publisher, the resident keeper and the intake
  do the same for theirs (`db.keep_open`) and make no manifest.
- THE START opens each collection on its own; one a maker holds, or whose
  folder is not there, is not opened and is said, and the node starts.
- THE SEEDER publishes and unpublishes a collection's served tree under the
  node's lock where held, else under the write lock for the time of it;
  refused, it says so once and asks again the next beat, announcing nothing.

**Cost, measured** (this container, beside a running suite): a unit
registered, asked and released 3.1 µs, `at_work.held` 0.16 µs; `db.stale`
9.3 µs (one `stat`), once a collection a round; `db.keep_open` with nothing
to do 10.4 µs per collection a beat. NOT MEASURED on the node's list or on
its drives. THE WAITS THAT ARE NEW: a verb on a collection the node does
not run (paused) is refused, naming the seeder, for the time a publish of
its served tree takes; the retirement's wait now covers the maintainers'
units, inside the same 60 s.

**Scenario owed with the AFTER.** A forget and a rename of a running
collection; a carry into a paused `.next` with the worker up; a start while
a make holds a collection.

**AFTER owed** (München, at the first of each): no `<root>/<name>/` standing
after a forget or under the old name after a rename; `[info:worker] <c>:
re-opened: its manifest file is not the one that was open` once after a
carry or a swap, and the card's counts those of the new manifest without a
restart; `[info:worker] <c>: not opened at the start: …` for a collection
being made, and the node up; `[warn:worker] <c>: … is still in a unit after
the retirement's bound` only for an index build or a publish longer than
60 s; round times unchanged (`louise dev schedule-report`).
## 2026-12-19 — a list of keys keeps its key: the archive residuals and `dev reindex` (key-lists-keep-their-key)

**What changed.** No stage, batch, pool or order; three statements return
the rows they returned. `worker_embed._RESIDUAL_SQL` (the documents inside a LOCAL
archive's range that its reads could not cover, asked 500 uids a statement by
the embed selection of a collection that has such residuals) and `louise dev
reindex`'s count and update (900 uids each) take the scope's columns out of
index selection with a unary plus, as #257 did for the fts lookup (pitfall
20): from about 50 uids up, with no `sqlite_stat1`, they were planned on
idx_documents_scope and read every document waiting for embedding (the
first) or every document in scope and extracted (the others).

**BEFORE, measured** (this container, SQLite 3.45.1, beside a running test
suite, a synthetic manifest of 1,000,000 documents through fts and waiting
for embedding, warm): the residuals' statement 171.8 ms per 500 uids;
`dev reindex` 168.8 ms the count and 174.1 ms the update per 900. By
instructions: 322,044 per 500 uids beside 30,003 waiting documents, and in
proportion to them. NOT MEASURED on the node: which collections hold
residuals now (`genesis.residual_uids`), how many documents wait behind them,
and what the statement costs cold on the pool — pitfall 20's own figure for
this plan there was 11.8 s per 500 uids on wikipedia.

**AFTER, here:** 2.2 ms per 500 uids; 0.6 ms and 2.5 ms per 900; 28,016
instructions per 500 uids whatever waits.

**Scenario owed with the AFTER on the node.** A collection embedding from a
local archive with residuals (wikipedia-nemo's kind), its embed producer at
work, others idle or not — said with the numbers.

**AFTER owed** (München): `python -m tools.sched_report --queries <that
collection>` — the new row "local-archive residuals (500 uids)" under its
100 ms flag; the embed producer's share of selection in `louise dev
schedule-report` before and after, if the collection has residuals at all.
If none does, the change is a cost that was waiting, not one being paid.

## 2026-12-23 — the scope index without the documents in error, and the pool learns what a part needs (live-index, pool-learns-memory)

**What.** Two changes, chosen together by the operator ("A and B").

- **A** (e08c0b00 and 43818262). `idx_documents_live`, the scope index
  `WHERE error IS NULL`, is built once at a collection's start. 06f2825f's
  rdf cursor is reverted: it missed a document reopened below it for up to
  300 s, and A removes the cost the cursor existed to avoid.
- **B** (docs/notes/pool-learns-memory.md). A pool child measures each row's
  rise in VmHWM. Per (manifest path, kind), the pool reserves the largest
  rise a row, rounded up to a MiB, after 8 parts. This replaces
  UNDECLARED_PART_PEAK_BYTES where nothing per byte is declared.

**BEFORE, measured.**

- München's py-spy, 2026-12-23: 35 % of wikipedia's pipeline thread in
  `_RDF_PENDING`, 0.48 s a call, reading 38,349 withdrawn pages first.
- München, 09:46Z: wikipedia's metadata parts reserved 1.1 GiB each, about
  two fitted the 2.9 GiB of room, and all 7 parse children sat idle. That is
  ~150k pages/h with 4.6M waiting.
- Here, on the family of test manifests (tools/sql_cost.py): 11 round
  statements whose cost grew with the errors.

**AFTER, here.**

- 0 round statements whose cost grows with the errors. Ten times the errors
  cost `_RDF_PENDING` the same reads.
- A learned part of 2 rows reserves 2 MiB plus the read cache (258 MiB),
  against 1.1 GiB.
- The measurement costs 6.4 µs a row (0.6 µs without it).

**Scenario owed with the AFTER on the node.** Wikipedia parsing metadata
with its backlog, the node in embed mode, and what else parses at the same
time.

**AFTER owed** (München):

- the one-time index build's line and seconds per collection at the first
  start;
- `python -m tools.sched_report --queries wikipedia` for `_RDF_PENDING` and
  the round selections;
- the "[parse pool] <collection>: a <kind> part now reserves …" lines, with
  their figures;
- the parse children busy against idle, and wikipedia's pages/h before and
  after;
- the cgroup's peak working set over the first hours, against the 24 GiB cap.

## 2026-12-24 — an embed stream settles a stretch of empty documents in wide reads (settle-empty-ahead)

**Scenario (BEFORE, München, 2026-12-24, live 962b571).** Embed mode, Nemotron the only encoder. The node was
65.7 % busy at 17,986 tok/s over the hour (`--throughput`). wikipedia-nemo is crossing the dump layer's redirect
stretch that wikipedia crossed on 10-30 and 11-01: in rowids 27,545,000–27,565,000, 14,530 empty rows were still
waiting, against 0 for wikipedia, with 310 real articles pending. Its stream: slots 4, window 65, group 130.
Its rounds take 6,000–23,000 documents and embed ~1,000–1,500 chunks.

**Phases (measured).** The selection takes 0.000–0.002 s at LIMIT 130 and 0.012–0.013 s at 4,096. `held_chunks`
takes 0.010–0.011 s for 130 ids and 0.125–0.129 s for 4,096. The mark (here, 300k rows) takes ~1.4 ms for 130
and ~35 ms for 4,096. About 0.2 ms an empty row today, 0.04 ms in wide reads.

**Change.** A read at least three quarters settled doubles the next one, up to `EMBED_SETTLE_READ_MAX` (4,096).
Any other read is a group again. A wide read's real documents beyond a group go back to the selection.
docs/notes/settle-empty-ahead.md.

**Expected.** About 3 s → 0.6 s of the stream's thread for each 14.5k-row stretch: under 5 % of a 120 s round.
Not the card's 34 % idle.

**AFTER.** To be completed on the node: wikipedia-nemo's rounds (documents, chunks) in the redirect stretch, and
its producer's py-spy.

## 2026-12-26 — one text per periodical title, a pass after the whole scan (one_text_pass)

**What runs when.** Nothing new in the round but `one_text_pass.ready`: control rows by key and, while a title
waits, one indexed probe for a pending parse. The pass runs on the scan's thread, after `slice_scope.apply`, where
Wikipedia's selection runs; once more when the parse has emptied. Collections of other plugins return at the first line.

**Measured** on a made manifest of 1.5M documents, 1.2M of them issues of 60,001 titles: `ready` 0.015 ms, the probe
0.004 ms, the first pass 13.8 s (60,001 rows moved), a pass with nothing to move 7.4 s, the index
on `work` 1.2 s to build, once.

**A plan caught by the table.** `ISSUES_SQL` was answered by `idx_documents_live` with a sort: the scope's
equality looked better than the title's range. `+in_scope`, `+error` leave it one index (app/manifest_queries.toml).

**AFTER.** To be completed on the node, when the collection is created.
