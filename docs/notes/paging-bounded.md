# Paging bounded by the host's floor (2026-11-29)

**What happened.** 07:56Z: the kernel's global OOM killer on the node. The B70 was
spilling into host RAM while chat models were swapped.

**Why it could.** Our engine's 0021 ("paging is the default": the operator's
page-instead-of-unload) sets `GGML_SYCL_BMG_VRAM_CHECK=0` for every model. A model the
card cannot hold is not refused: the xe driver moves memory to host RAM, without a bound.
LocalAI's 0027 maps a backend's refusal of the moment to 503, but no backend refused. The
keeper (#1019, main `71aaca99`) watches the host every 60 s and unloads idle models. A spike
faster than that beat it.

**The guard, at allocation time, in every engine process** (staged 0038 = inner 0029;
`engine-bounded.series`, `f938ab6af776`). It was the architecture session's to approve,
and approved on three conditions (2026-11-29), each met as below.

- **A buffer that would PAGE goes ahead only while the host keeps its floor.** The part of
  it beyond the card's usable free memory must leave MemAvailable at or above the floor.
  Otherwise it is refused, as upstream's VRAM check refuses, with a reason that begins
  `no_room_on_device: `.
- A buffer that fits the card is never refused. With the VRAM check on, this does not run.
  An unread MemAvailable refuses nothing. Nothing computed changes (invariant 12 untouched:
  it admits, it never computes).
- **ONE FLOOR (condition a).** The floor is the keeper's `park_host_floor_bytes`, the same
  setting parking reads. LocalAI's server (staged 0039, no engine series) mirrors it into a
  file, decimal bytes, written whole and renamed into place. It gives every backend the
  file's path in `GGML_SYCL_HOST_FLOOR_FILE`, before the model's own env. The engine reads
  it at each buffer it weighs, so a moved floor holds for the next buffer. No number of the
  engine's own: no file, a malformed one, or 0 is no floor, and paging is unbounded as
  before.
- **THE REFUSAL (condition b).** LoadModel answers a load refused that way as a request's
  refusal of the moment: gRPC RESOURCE_EXHAUSTED and `no_room_on_device: <why>`. LocalAI's
  0027 then says 503 with Retry-After, without the load-failure cooldown, and the keeper's
  make_room makes room and retries.
- **NOT COVERED:** memory another process puts on the card (torch, OpenVINO) pushes our
  idle buffers to the host with no allocation of ours to weigh. Only the keeper's beat
  sees that.

**Checked here.**

| check | result |
|---|---|
| the engine's decision, standalone (`tests/test-sycl-page-guard.cpp`) | 14 cases |
| `common.cpp` | compiles with icpx |
| the gRPC server's mapping (`park_reply_test.cpp`) | 4 cases more |
| the gRPC server | builds against the rebased llama.cpp |
| LocalAI's `pkg/model` (3 specs for the mirror) | 282 of 282 under `-race` at 0039's commit (recounted 2026-11-29 by Tensor: the 285 first written here was not reproduced); `go vet` clean |

One existing spec's log buffer is now behind a mutex: it raced with the exit watcher once
the backend's start does a little more work.

**Before it goes live (condition c), on the B70, with 0039's server:**
1. A load that would page, with the host above the floor: it goes ahead.
2. The same load with the host held under the floor: refused 503 with Retry-After, while
   the loaded models keep answering.
3. The floor moved by the keeper: the next load follows it.

Then every gate of the engine, as for any engine.

## The live engine (2026-11-30, München: the global OOM at 22:04Z)

**What happened.** On a78806c, with #1090 live, München's describer harness sent plain
`/v1/chat/completions` requests straight to LocalAI. The first one, at 22:01:56Z, loaded
`louise-describe-qwen3.6-35b-a3b` in embed mode. Six models were resident: three encoders, the
reranker, madlad and qwen3.5-9b. These are the xe fdinfo sampler's readings, every 1 s:

| measured | before | after |
|---|---|---|
| GTT across the llama.cpp backends | ~2.8 GB (21:50–22:01) | 18.5 GB at 22:03, 23.4 GB at 22:04:14 |
| pid 11679 | VRAM 1,534 MiB, GTT 6,400 | VRAM 1, GTT 7,933: evicted to the host |
| the host | | processes' RSS 31.4 GB + GTT ~23 GB = its 61 GB, no swap |

At 22:04:14Z the kernel logged `global_oom` and killed a 1.4 GB parse child of the EUR-Lex5 records
build. The describer itself held ~15 GB of GTT, until it was unloaded at 22:33Z.

**Why nothing bounded it.**
- The live engine (2730aa92d06d) does not carry 0038, and the node's LocalAI does not carry 0039:
  `GGML_SYCL_HOST_FLOOR` occurs 0 times in the installed backends.
- Louise never saw the load: no `card:` line, no cold-start record. A request sent straight to
  LocalAI loads its model with no room made, and only the engine can weigh it.
- Two holes in Louise that the same load would have found through her own paths:
  - The describer's reads (`Describer.read`) and its wake (`step_create.warm`) loaded the model by
    a plain request, never through `model_load.ensure_loaded`, so neither room nor A (#1090) applied.
  - Where `make_room` could make no room and nothing was working, the load "went as before", into a
    full card, with nothing counted against the host. `_page` had refused to page for the host's
    sake; the load then paged anyway.

**Staged.**

| part | what | where |
|---|---|---|
| engine | `engine-host.series` = `engine-memory` + 0038, applied unchanged: its outer and inner parts apply to the live tree | `ab5574b6d386` |
| server | 0039, the floor file (`park_host_floor_bytes`, 12 GiB on the node) | with 0043's server |
| Louise | the describer's reads and wake load through `ensure_loaded`; a load whose overflow would leave the host under its floor plus a context's reserve is deferred (`model_evict.host_short`, `Outcome.host`), never sent; an unread host refuses nothing, as the engine's guard | app/engines/model_evict.py, app/hold/describer.py, app/hold/step_create.py |

**Checked here, on the live tree.**

| check | result |
|---|---|
| the inner patch on the live llama.cpp (engine-memory applied) | applies cleanly |
| `tests/test-sycl-page-guard.cpp` | 14 cases |
| `common.cpp` | compiles with icpx |
| `park_reply_test.cpp` | 25 cases |
| the gRPC server (CPU) | builds against the live tree, 0038 and 0041 applied |

**Before it goes live, on the B70, with `engine-host.series` and 0039's server.** These are the three
checks above:
1. a load that would page, with the host above the floor, goes ahead;
2. the same load with the host held under the floor is refused with 503 and Retry-After, while the
   loaded models keep answering;
3. a floor moved by the keeper is followed by the next load.

Then every gate of the engine, as for any engine.

**On the B70 (München, 2026-11-30 23:54–23:57Z): all three PASS.** Engine `ab5574b6d386` with LocalAI 0039
(0032's server + 0039). The worker was stopped, and the floor file was read before and after each load.
Setup:
- `louise-chat-qwen3.6-35b-a3b` resident, on the live engine;
- a twin of the describer, on the new engine, carrying no concurrency group;
- "under the floor" made by moving `park_host_floor_bytes` above MemAvailable, never by filling the host.

| check | floor | result |
|---|---|---|
| 1. a load that pages, host above the floor | 8 GiB | 200; GTT 453 → 13,805 MiB; both models loaded |
| 2. the same load, host under the floor | 60 GiB (file 64424509440 before and after), MemAvailable 45,892 MiB | 503, Retry-After 2, `no_room_on_device`: "999 MiB of a 2008 MiB buffer would page to the host, which has 45771 MiB available and keeps 61440 MiB (the host's floor)"; the card had 1008 MiB usable. The resident answered 200, pid unchanged (2352170) |
| 3. the floor moved back | 8 GiB | the next load 200, no load-failure cooldown; GTT 13,332 MiB |

The floor was restored to 12884901888 afterwards.

Two first runs measured nothing, for whoever repeats this:
- LocalAI's reclaimer evicted the idle resident to make room, so nothing paged.
- The twin had inherited the describer's concurrency group (`louise-large-chat`, shared with the chat
  35B), and the group evicted the resident, not memory.

A twin for a paging check carries no group, and its resident must not be the reclaimer's to evict.

**Live (2026-12-01).** München's swap pass, as for engine-memory:

| step | result |
|---|---|
| byte check | identical |
| five llama.cpp gates, 3 fresh loads | exact; fingerprints identical: wikipedia bge-m3 (worst 0.999939), gutenberg qwen3-embedding-4b (worst 0.999226, 2,062 s), pubmed medcpt-query, NeuRIS and wikidata nemotron-1b (worst 1.000000) |
| unloads | 20 of 20 fast, every exit code 0 |
| step 5, MADLAD | T4 one at a time: 375/379 identical to P3's one slot, the same 375/379 as on `2730aa92d06d` (the known one); 345/379 identical to torch; median 0.48 s a translation (0.42 s on 11-29). T3, the same group twice: 625/626 identical (626/626 on 11-29) |
| step 5, rerank and chat | running when München's session closed (01:29Z) |

The backout copy is in `localai-backends-bak-host-*` (engine `2730aa92d06d`, server 0032).

**Open after step 5 (MADLAD is a translator: determinism is mandatory for embedders only, operator 2026-11-08).**
- **T3's one mismatch.** 0038 never changes a value: it admits or refuses an allocation. It does change
  timing. With paging on, each BUFFER allocation (each context made on demand) now asks the device for its
  free memory and reads `/proc/meminfo` and the floor file, where before 0038 nothing was asked. A request
  shifted into a wave of another size runs another batch kernel, and a near-tie in greedy decoding flips,
  the same mechanism as T4's known four. To tell:
  - `no_room_on_device` in step 5's logs (expected 0);
  - the mismatched query's first differing token and its two waves' sizes;
  - T3 twice more: a different query or none each time is wave composition.
- **The median, 0.42 → 0.48 s.** This may be the device query's cost at every buffer. To measure: an A/B on one
  twin, T4 back to back on `2730aa92d06d` and `ab5574b6d386` under the same load. If it holds, the fix
  decides identically: ask the device only when MemAvailable less the buffer could fall under the floor, and
  once per process for the baseline. A host far above its floor then never pays the query.

## A person's question held by the floor while the ARC held 13 GB (2026-12-10)

**What happened** (München, the question "Parlami della Repubblica di Weimar.", 15:25:21Z, 70.6 s).
- The node was in query mode. gutenberg's query encoder (vega-qwen3-embedding-4b, 5,685 MiB) and the reranker
  (louise-rerank-nemotron-1b, 3,348 MiB) were cold, on a card full of the question's own models and of the voice
  (pinned 120 s after its last call).
- What could give way held 1 MiB. A question pre-empts and never pages (`make_room` `preempt`), so the host was
  checked (`host_short`). Both loads were refused by the floor:
  - 15:26:00Z: "the 5,705 MiB it is over the card would page to a host with 17,088 MiB available, under its floor
    of 12,288 MiB plus a context's 3,262: the load waits";
  - 15:26:32Z: the reranker, 3,368 MiB over, 16,813 MiB available.
- Each waited `WORK_WAIT_S` (30 s), then:
  - the dense leg was withheld;
  - the list was given in fused order, not reranked.

**The host had the memory.** MemAvailable does not count the ZFS ARC. These are arc-day's 5-minute samples:

| time | ARC | MemAvailable |
|---|---|---|
| 15:22:40Z | 13,255 MiB | 16,941 MiB |
| 15:27:40Z | 2,065 MiB | 23,045 MiB |
| 15:32:40Z | 16,371 MiB | 20,925 MiB |

The kernel took about 11 GB back from the ARC within minutes. Counted, both loads would have paged without touching
the floor.

**Fixed here:** the cold-start record cut a deferral's reason at 200 characters, before the part naming the bound.
It now keeps the reason whole up to 403 characters, otherwise both ends (`model_load._ends`). The log's own line
was always whole.

**Decided (the operator, 2026-12-10, verbatim: "1 but it takes some seconds so it's a last resort for the future,
2 and 3 yes"; the ARC's `zfs_arc_sys_free` stays 6 GiB, nothing changes on the host).**
- **2, built** (app/engines/model_evict.py `make_room` `question`, `before_load`, `step_goes_on_without`; reworked
  after München's review of 685e20b5, which was NOT READY: it stopped models and then dropped the step all the
  same, paged beside a gate's pin and beside the question's own busy chat, let the plan's room
  (`question_card._lru_room`) page, and let two legs read the host before either paged).
  - A question's load pages AS ANY LOAD OF ITS MODE. Where nothing works on the card it pages first and unloads
    nothing. Beside work — the question's own (the answer being written), a pin's, anyone's — it never pages
    (rule A, 2026-11-30): a busy model it does not use gives way (pre-emption, 2026-12-07), and where that leaves
    nothing working beside it the rest pages; otherwise the load waits for the work as any load does.
  - Before anything gives way, the remainder is checked against the host's floor: a page the host cannot take
    stops nothing. The fewest stops: the busy models it may take, then the ones that park, and only where the host
    needs it the others. An unread host stops nothing for a page.
  - Its own models give way only by parking while a page could take their room (Belady's order over the chain's
    `next_use`, which item 3 supplies), and by a stop only where the floor refuses the page.
  - A page PROMISES its bytes under the lock it read the host with (`_paging`, until the load ends): a second
    leg reads the host with the first one's bytes counted out. The engine's own guard (0038) still checks each
    buffer; a cgroup reservation is the standard we did not adopt (one process, one card). München's second
    review (dc32926a) closed its two leaks: a return brought by the caller's own request
    (`model_load.returns_on_request`) holds its promise until that request has been answered, and a room paged
    outside a load (the keeper's preload, the mode switch) ends its promise with the warm's block
    (`room_made(server, model)`) unless a load of the model is still in flight.
  - In embed mode too (the same review, C): a question's pre-emption no longer lets the mode's own page go
    beside work no giving way removes: the load waits for a batch's pin, as any load does.
  - A park is counted at what its last park here took off the card (the weights only), not at all its process
    holds; a first park is counted whole, and what it leaves short is stopped as before.
  - Where the floor refuses, a step that has a fallback is dropped AT ONCE (`Outcome.dropped`, a LoadDeferred
    with no wait in its bound): the dense leg is withheld, the reranker leaves the fused order, the query stays
    untranslated, and the model is asked again with the next request. The answer and the voice have no fallback
    and keep their bounded wait, as does every load that is no question's.
  - **The question of 15:25Z would still be dropped**, only at once instead of after 30 s: 17,088 − 12,288 =
    4,800 MiB above the floor is less than the encoder's 5,705 MiB over the card plus a context's 3,262. Only
    item 1 (the ARC counted) or item 3 (the chain's models parked ahead) would have given it the room.
- **3, the engine session's, a design** (the operator, the same day, verbatim: "Point 3 was actually a design note:
  the query has a definite workflow; every module can be pre-loaded while the previous is processing and unloaded
  afterwards. At the end the first model of the chain is loaded again"). The question's chain is fixed (speech to
  text, translation, the query encoders, the reranker, chat, the voice): while one stage runs, the next one's model
  is loaded; a finished stage's model gives way, parked where admitted, else stopped; at the end the chain's first
  model is loaded again, so the next question starts warm. How a finished stage's model leaves the card (the
  operator, the same day, verbatim: "Both: parked where possible, else paged"): parked where its run is admitted to
  park, otherwise left loaded and unprotected, so the driver pages it to host RAM when the next load needs the
  room; never stopped for being done. It extends the question card's load-ahead
  (app/ask/question_card.py `load_ahead`, `after_search`).
- **3, built** (app/ask/question_chain.py; the steps in app/surfaces/web.py and app/surfaces/api.py):
  - THE CHAIN. A question's stages, each with its models in the order of use:
    - `heard` (voice activity, speech to text): a spoken question only;
    - `search` (chat for the language, the translation model under Quality, the query encoders, the rerankers);
    - `answer` (chat);
    - `voice` (text to speech).

    There is one chain per person (the relay's owner) in this process. A later stage moves it on; an earlier stage starts the
    next question's. A chain with no step for 120 s is dropped.
  - WHAT STAYS (`protected`). The running stage's models stay, with the next stage's, and any model the chain used before and
    uses again later. After the last stage, "the next" is the chain's first model.

    Every other model of the chain gives way when a load needs its room:
    - **Order:** `next_use` (Belady's MIN, now a tie-break in `room_order`; Amended 2026-12-23: the order in which models give their room is docs/notes/room-order.md (R1); where this says otherwise, that note stands.). A finished model goes before any model still needed; among those,
      the one needed furthest ahead goes first.
    - **How:** the way `make_room` already gives a question's room. A model is parked where its run is admitted; otherwise it is
      paged, where the mode pages. It is stopped only where the host's floor refuses the page, or where the mode unloads.

    A model asked outside any chain is protected as before. With no chain live, the protection is today's.
  - AFTER THE SEARCH. With a chain live, the query encoders that `after_search` gave up for the answer's room are parked where
    admitted, else left loaded for the answer's own load to page. They are never stopped.
    - The plan's room (`_lru_room`, which stops what it takes) keeps every model of a chain.
    - Not changed: the voice's stop before the search (spec 3). The voice is not a finished stage.
    - **A park beside the decode, measured** (München, 2026-12-11 12:08–12:11Z). Architecture had asked whether a park
      had ever been measured while another model computes.
      - Setup: `park_http.py beside` (c403f9f6), `-n 10`, 512 tokens, the park at token 64, on the live LocalAI (engine
        2e4a80fb0fc3, server 0019, TrueNAS 27.0.0). The copy was bge-m3 FP16 (577 MiB, park: true) beside the live
        9B q4-p0 chat. Output: /root/measure/beside-20261211T1208/out.txt.
      - Safe: 10 of 10 parks were parked, counted, and came back with the same bytes. Every answer was whole and
        the same text as alone. No pid changed. No xe reset, hang or error in the journal for 12:05–12:15Z.
      - Free:
        - the decode ran at 44.6 tok/s beside a park (median; 42.9–47.6), against 43.8 alone;
        - the longest wait between two tokens was 33 ms median (max 48) across a park, against 38 ms alone;
        - a park took 178 ms median (168–231 ms).
      - The return after the answer took 2,326 ms median. Rounds 1–2 took 8.1 s and 9.0 s, then 1.9–2.7 s.
      - So item 3's park of a finished query encoder while the answer is being written stands as built. Rule A is
        about PAGING beside work, and it is not changed. Only one small copy beside the 9B was measured; a
        multi-GB park beside the 35B was not.
  - PRE-LOADED. `load_ahead` is not changed: it loads the plan into measured room, so nothing pages beside work (rule A).
    Its room can now come from a finished stage's model.
  - THE END (`end`, when the answer has been written, or has failed). The chain's first model is loaded again if it is off
    the card (a parked one is off the card):
    - a spoken question reloads its `heard` stage;
    - a typed question reloads its first model (chat).

    The reload is Louise's own load (`model_use.not_work`, like the keeper's preload). It pre-empts nothing, and a load that
    would page beside the voice's work waits like any load. It runs on its own thread, so the next question does not wait
    for the keeper, which loads nothing until 300 s after the question's last step.
  - The evidence record (docs/notes/paged-or-parked.md) shows how each finished model was met next: resident, paged,
    parked or cold.
- **1, THE FUTURE STEP, a last resort, not built.** Count the ARC the kernel can take back (arcstats `size` −
  `c_min`, as htop counts it) as available, once 2 and 3 have made what room they can. The ARC gives memory back
  only over some seconds (15:22:40Z 13,255 MiB → 15:27:40Z 2,065), so it is a fallback, not a first answer. What
  it would take:
  - the same count in Louise's `host_short` and `_page`, and in the engine's per-buffer guard (0038 reads
    MemAvailable itself; otherwise it refuses what Louise lets go). That is a new engine, and every encoder gated
    on it;
  - a row on the node before it is used: a load paging 6 GB into a host under the floor while the ARC is full,
    with MemAvailable, the ARC and GTT sampled each second, and MemAvailable never under `zfs_arc_sys_free`;
  - `zfs_arc_shrinker_limit` read first: a non-zero limit throttles how much the kernel's shrinker takes per
    call, and a GPU spill outruns it (the global OOM of 11-30).

71c55f81 (the voice's pins released at a question's start) does not reach this case: the bound was the host, not
the pins.
