# The card's room: one order for every path (R1 built whole)

*2026-12-23, architecture. Written before any code, on the operator's word: "Review all the design
notes before implementing", "Write the design note before any code", "No patch is admitted, only a
design fix." It replaces branch `query-mode-tier1` (3aa2fcba, b7553497), withdrawn before deploy.*

## 1. What happened, and which rules were not built

2026-12-23 10:51:30Z the operator switched the node to query mode (München's log, local times):

| local | what |
|---|---|
| 11:51:32 | the keeper parks bge-m3 and unloads TTS, medcpt-article, MADLAD and qwen3-4b to load the 35B (24,339 MiB) |
| 11:51:49 | the 35B is loaded, and in the same second unloaded ("last used 16.5 h ago") for `vega-nemotron-3-embed-1b`, asked by corpus work still in flight (gutenberg-nemo) |
| then | the keeper's preload loads the 35B again, and unloads it again to preload `vega-bge-m3` (616 MiB); the 35B's next preload fails, `no_room_on_device` |

The code did what it says. The rules the operator set on 12-20 had been written down, in
voice-first.md §13–16, and not built:

1. **R1 (§14, §16): the cheapest moves to bring back first, the biggest model last.** In the code,
   `model_evict.eligible` still sorts by oldest real use (rule of 11-16). The 35B, unused for 16.5 h,
   was the first model to go.
2. **B2 (§4): in query mode the question's path comes first.** Rerankers and encoders give way.
   `resident.TIER_OF` still puts the rerankers in tier 1, and no room-maker reads a tier.
3. **The known future (§14.1).** The models of the collections the reader has selected are needed
   soon. The node does not know the selection: it lives only in the browser (`ask.scope`). So
   the keeper preloads the query encoders and rerankers of every collection it serves.

The withdrawn branch added a role list, a keep flag and "chat last" as a special case, beside the
old order. That is the patch this note replaces.

## 2. The rules in force, read from every note

Four readings cover every note that names the card's room: voice-first.md (all of it);
parking-step-2, parking-keeper, parking-prototype, paged-or-parked and paging-bounded;
ask-card-workflow, room-on-the-card, models-beyond-the-card, idle-context-brief,
out-of-memory-refusal, translator-choice, qwen4, moe-expert-record, stt-on-igpu, scheduling and
architecture-layout; STATUS.md and 07 §7.8. Below are the rules the design keeps, in four groups.
The operator's words are quoted where the note quotes them.

**What may never be touched (constraints; R1 orders only what they leave):**

| # | rule | source |
|---|---|---|
| K1 | A pinned model (a gate's, a pass's, an embed batch's) is never given away; a pin LocalAI holds that Louise's record does not is the operator's | ask-card-workflow spec 7; model_evict |
| K2 | Nothing is moved beside work: no page while a model computes (rule A, 11-30; 0053, 12-06) | paging-bounded:200; qwen4:764 |
| K3 | A busy model goes only to a person's question, and only one it does not use (12-07, "the query should have the highest priority") | paging-bounded:201 |
| K4 | The question's chain: the running stage, the next one, and what it uses again stay (12-10); one chain per person, dropped after 120 s | paging-bounded:226-254 |
| K5 | B3: in query mode, a load that is no person's question's never unloads a model used in the last 5 min; it pages or waits | voice-first §10.1 |
| K6 | Embed mode: an embedder used within 30 min is not unloaded; what remains short pages, at most 3 GiB over the card (12-02); the embedders have the priority (12-17) | model_evict; room-on-the-card |
| K7 | The host's floor (`page_floor_gib`, the park floor that mirrors it) and a context's worth above it; a load that would go under it is deferred, never sent | paging-bounded:94; parking-keeper:48 |
| K8 | Nothing is unloaded for being idle, only for a load that needs the room (11-08) | model_evict |
| K9 | Paused or seed-only: nothing is unloaded | model_evict; resident |
| K10 | A gate's twin never pages and is never a victim | gate_twin |
| K11 | One chat model at a time (group `louise-large-chat`, 12-14: "make it permanent"); LocalAI's group, not this order, unloads the other one | STATUS:563-581; voice-first §9.3 |
| K12 | A person's question's own set stays while it is open: never its chat model, translator or reranker, never one of its own for its load ahead (11-09, 11-24, 11-29) | ask-card-workflow:25; STATUS:2993, 2812 |
| K13 | A load that is no question's never takes a model used more recently than the model it loads (the horizon, 11-16) | model_evict; scheduling-log:2858 |
| K14 | Embed mode: no load pre-empts, a question's included; it waits, longer (12-17) | model_evict |

**Which move a model can take (voice-first §14, "Which move"):**

| move | when | source |
|---|---|---|
| PARK | its file says `park: true`, LocalAI lists `parks`, its run is admitted to park (counted cycles, bound to the process, not in its first 2 min), the floor is not 0 | parking-keeper:357-400 |
| PAGE | a plain-malloc model, for a plain-malloc load (never for a parkable commit, §12.6 P1), within the floor, never beside work, within the mode's bound over the card | voice-first §12.6, §14 |
| UNLOAD | always, after every park and page that could cover the need | voice-first §14 |

The chat models and MADLAD do not park (no context on demand: moe-expert-record:349, qwen4:626).
The 35B's page is refused below the host's floor (12-17, 23.8 GB against ~20 GB available).

**The order (R1, voice-first §14–16; the operator 12-20, 17:10Z and 17:45Z):**

- "page or park, whatever fits better. These are the first options before unloading."
- "the combination that has the lowest cost to bring back what you are moving out".
- Models needed soon are unloaded "in ordine di costo … lo scarico per ultimo il più grosso".
- The cost of moving model *m* out to state *s* is `bring_back(m, s) × use(m)`. `bring_back` is
  the measured median time to first output when met in *s*. `use` is how soon it comes back.
- GreedyDual-Size (Cao & Irani 1997) among the models not needed soon. A knapsack is not adopted.

**What is loaded before a question (the keeper and the chain):**

- At rest in query mode: the chat model, MADLAD over the card by paging only (12-08, §14.2), the
  TTS, and the selected collections' query encoders and rerankers (§14.1, operator today: "in
  query mode only the embedders belonging to the selected collections are supposed to be loaded
  before the query").
- In embed mode the keeper preloads only the encoders of collections embedding `all` (12-17).
- The keeper preloads, never pins. It loads one model at a time and nothing while a question's
  claim is held.
- A question loads its chain ahead into measured room (11-24, `load_ahead`).

## 3. Where the notes disagree, and which word stands

The later operator word stands, and the note it replaces is amended to point here:

| older rule | later rule | stands |
|---|---|---|
| Park where possible, else page (12-10, paged-or-parked:16) | "page or park, whatever fits better" (12-20, §14) | 12-20: per model, the cheaper |
| Among the chain's models, Bélády: the one needed furthest ahead first (paging-bounded:249) | needed-soon models cheapest first, the biggest last (12-20, §16) | §16, below K4, which keeps the running and the next stage whole. Bélády decides only between needed-soon models of equal cost |
| Ask spec 2: corpus encoders are UNLOADED actively for a question (ask-card-workflow:18) | park or page before any unload (12-20) | 12-20: the question's room comes from R1 like any other; corpus encoders are not needed soon in query mode, so they go first |
| Ask spec 3: the TTS unloaded before the search; spec 4: the smallest encoder that gives the room alone, else the largest (ask-card-workflow:22-24) | R1 | R1. The TTS is needed soon in query mode, so it gives way by park or page first and is unloaded only after every model not needed soon |
| `_lru_room`, `make_room`, the refusal's recovery (`room_for_refused`), `host_claims`: oldest real use first (11-16) | R1 | R1. "Oldest" survives as GreedyDual-Size's ageing |
| The gate twin: idle document then query encoders, the largest first (11-12) | R1 | R1 for the order; its protections stay (never chat, rerankers, speech, busy, pinned) |
| A parked model gives way last, then is stopped (11-25) | R1 | R1 gives the same answer by cost: what a parked model holds on the card is small, so its cost per GiB is the highest |
| Embed mode "C" (12-02): unload past 30 min, page otherwise | R1: park or page before any unload, 30 min kept as a constraint (§14 "What R1 replaces") | both: PARK first (it is safe beside work and costs a copy), then unload the models past 30 min in R1's order, then page what is still short, within 3 GiB over the card. The 12-02 rule's page-last stands: in embed mode a page is nearly always beside work (K2) |
| The microphone in embed mode: "the embedders have the priority" (12-17) | §13 (12-20): VAD and STT load at once, in every mode | 12-20 |
| 07 §7.8: tiers with rerankers in 1 and MADLAD in 4; `make_room = "unload"` for embed and custom mode | B2 (12-20), 12-02, R1 | the later words. **07 §7.8 is amended in the same commit** (§5) |
| §13: the chat model after every other, by name | §16: "The 35B is no longer a special case. It falls last by its own cost" | §16 |
| The keeper's preloads keep unload (room-on-the-card:83) | R1 "for EVERY room the app makes" (§14) | R1; a preload is still no question, so K5 and the tier rule bind it |
| VAD and STT on the CPU, outside the card (ask-card-workflow:16, stt-on-igpu:24) | on the card (München's readings, §1b) | §1b; they are tier 1 |

## 4. The design

### 4.1 One decision, `app/engines/room_order.py`

Every path that gives the card's room back asks ONE function for its moves:

```
plan(server, need, loading, *, question, preempt, protect) -> Plan
Plan.moves: [(model, PARK | PAGE | UNLOAD, cost_s, measured)], in order
Plan.kept:  [(model, why)]   # what a constraint kept, by constraint
Plan.short: bytes            # > 0: the room cannot be made; the load is deferred
```

The callers are:
- `model_evict.make_room`: every cold load, the keeper's preload, a run check's load,
  `make_room_for`;
- `model_evict.room_for_refused`: the recovery after a 503;
- `question_card.free_card`, `_lru_room`, and the spec 3/4 room before the search;
- `model_evict.give_back_to_embedders`;
- `gate_twin.make_room`;
- the keeper's host claims, `host_claims`, which today stops the parked model used longest ago. Each path still CARRIES OUT the moves its own way
(`give_back`, the park route, the unload, letting the driver page). None of them orders by itself
any more. A test holds that no other module sorts victims.

**As built (2026-12-23).** `plan(server, loaded, *, loading, question, next_use) -> Plan(order,
kept, facts)`: the candidates the constraints left, in order, and what B2 kept, with why. The
shortfall and the moves stay `make_room`'s: it walks the order, parks or stops, and defers with
`Outcome.above` where B2 kept what the room needed. PAGE is not a per-model move: the driver
pages, and `make_room` tries it first where the mode allows, as before. The host's floor
(`host_pages`, which stopped "the largest first") follows the order too. A read that fails gives
the smallest first and the biggest last, never a guess the other way.

Not room-making, unchanged: the mode switch's unload of the old chat model (K11, worker_models),
the unload of embedders no held collection names (worker_publish), and the describer's reload
(read_run).

### 4.2 What it knows about each model

| fact | from |
|---|---|
| size on the card, parked, busy, pinned, last real use | as today (`/system`, `model_use`, `model_pins`) |
| tier | `resident.TIER_OF`, THE table (below) |
| the moves it can take | §2 "Which move": `_may_park`, the load's kind (parkable commit or plain malloc), the floor, the mode's bound |
| `bring_back(m, s)` for s ∈ {paged, parked, cold} | `app/model_costs.json`, written by `tools/measure/paged_or_parked.py --write` from the admin traces (median time to first output, with n), as `app/model_loads.json` is written from the profile |
| `bring_back` unmeasured | paged: size ÷ 3 GiB/s; parked: size ÷ 16 GiB/s + 0.3 s; cold: `cold_max_s` from model_loads.json, else a third of its load bound. Said as estimated |
| needed soon | §4.4 |
| the chain's next use | `question_chain.next_use` |

**THE TIER TABLE** (B2, §4): **1** chat, translation, TTS, STT, VAD; **2** query encoders,
rerankers; **3** document encoders and every other model. The rerankers move from 1 to 2. The
keeper's budget, the question card's roles and the room order read this one table.

### 4.3 The choice

1. **The constraints K1–K14 decide first.** What they keep is said in `Plan.kept`.
2. **B2, query mode, a load that is no person's question's** (`question`, `preempt` false), e.g.
   corpus work in flight, a preload, a run check: it takes room only from models of its own tier
   and below. A higher tier's model is kept, and if the room cannot be made without it, the load
   is deferred (`Outcome.deferred`). Deferral is not failure: the documents wait, nothing is
   written to them. A person's question pre-empts as before (K3).
3. **Moves before unloads.** For each candidate that can park or page, the cheaper of
   `bring_back(m, parked)` and `bring_back(m, paged)`. Moves are taken in the order of §4.3.4's key
   until the need is covered. A page counts only what the driver can move, within the floor and
   the bound; a park counts what it gives back.
4. **Then unloads, only if still short**, in this order:
   - the models NOT needed soon, by GreedyDual-Size: `H = L(last use) + cost_cold / GiB`, the lowest
     first, where L is the inflation in force at the model's last real use. L rises to each
     victim's H and is kept in node.sqlite, so the web and the worker age the models alike;
   - then the models needed soon, `bring_back(m, cold)` cheapest first, the biggest last. A tie is
     broken by Bélády (needed furthest ahead first).
   - The 35B is last in query mode because its cold cost (39.7 s) is the highest, not by name.
5. **Nothing is unloaded if every allowed move together would not make the room** (as today,
   `victims`). The load is deferred.

### 4.4 Needed soon, by mode

| mode | needed soon |
|---|---|
| query | the mode's chat model; MADLAD (preloaded in query mode, 12-08); the TTS; the query encoders and rerankers of the collections the readers have selected (§4.5); a live question's chain |
| embed | the document encoder of each collection embedding `all` (the keeper's set, 12-17) with documents in flight or waiting (`stats.feeders()`, the worker's own reading; §16's con: a backlog read empty while its next batch is scanned can lose its encoder) |
| custom | the union of query's and embed's (custom is the node as before modes: both kinds of work run). B2 and B3 do not apply |
| any | VAD and STT while the microphone is open (B1) |

### 4.5 The selection, known to the node (operator, 2026-12-23: "B")

The selection is the LAST QUESTION's: the collections it searched, until the next question.
- The question path writes them when its search starts (`node_state`, key `last_question_scope`).
  It is a record of use, like the encoders' use record, not a setting: it survives a restart.
  Invariant 10 is about settings.
- The row in `app/collection_refs.toml` lets it follow a rename and end with a forget.
- The page sends nothing. The earlier `POST /ask/scope`, its per-reader memory and its 12-hour
  expiry (a94844bd) are removed.
- The keeper preloads in query mode only:
  - the chat model;
  - MADLAD, by paging only;
  - the TTS;
  - the query encoders and rerankers of the last question's collections.
- Before the first question, it preloads no query encoder. The first question loads its own
  (`load_ahead`).
- *Con, accepted with B:* after the reader changes collections, the next question meets the new
  ones' encoders cold (15–22 s).

### 4.6 What a room line says

Each line names its moves and their costs, what was kept and by which rule. For example: "card:
parked bge-m3 (~1.1 s to bring back), paged medcpt-query (~0.4 s); unloaded qwen3-4b (~16.0 s,
not needed soon) for vega-nemotron-3-embed-1b — 1,840 MiB needed; kept the 35B (39.7 s, tier 1:
a load that is no question's takes no room from a higher tier)". "Asked by" stays (§10.1).

### 4.7 Every timing is the file's (operator, 2026-12-23: "make any hard coded timing configurable (i.e. K4 120s) for future tuning")

Every timing that a room rule, the keeper, the question's chain or a mode switch reads becomes a key of a
new `[room]` table in platform.toml. That table is desired state (invariant 10), read again on edit, with no
restart. The table below names each key, today's constant (its default), and the rule it times.

- One module, `app/engines/room_timings.py`, holds the keys. `get(key)` returns the file's value, or the
  module constant named in the table. So the constant stays the one default, in one place, and a test
  that sets it still holds.
- The parsed file is read again at most once a second. Size and mtime decide only when to look again;
  the content is what is read (CLAUDE.md, content identity).
- A value must be a positive number of seconds. Anything else refuses the file, as every `[models]` key
  does.
- Not in the table: HTTP timeouts, cache lifetimes of reads, and log rate limits. They are about a
  server's answer or a log, not about what stays on the card.

**The tests:**
- every key's constant exists and is read only through `get`;
- 07 §7.8 lists every key with its default;
- a file value reaches the rule (K4's 120 s set to 30 s drops a chain after 30 s);
- a source scan of the room's modules refuses a new `*_S` constant that is not in the table.

| key | default | rule | constant today |
|---|---|---|---|
| `chain_idle_s` | 120 | K4: a chain with no step is dropped | question_chain.CHAIN_IDLE_S |
| `conversation_s` | 300 | K5, B3 | model_evict.CONVERSATION_S |
| `embed_recent_s` | 1800 | K6, embed mode's 30-minute line | model_evict.RECENT_S |
| `embed_late_s` | 120 | K14: a question's longer wait in embed mode | model_evict.EMBED_MODE_LATE_S |
| `question_linger_s` | 300 | corpus work stays aside, and the keeper loads nothing, after a question's last step | dispatch.QUESTION_LINGER_S |
| `embed_pin_idle_s` | 120 | an idle embed stage's encoder pin | worker_shared.PIN_IDLE_S |
| `room_wait_s`, `room_poll_s` | 10, 0.5 | the wait for the card to show freed memory | model_evict.ROOM_WAIT_S, ROOM_POLL_S |
| `work_wait_s`, `work_poll_s` | 30, 1 | a load that waits for work beside it | model_evict.WORK_WAIT_S, WORK_POLL_S |
| `page_again_s` | 3600 | a model whose paged load failed gets its room by unloading | model_evict.PAGE_AGAIN_S |
| `paging_held_s` | 600 | how long a page's promise of host memory holds | model_evict.PAGING_HELD_S |
| `host_idle_s`, `leftover_again_s` | 60, 3600 | the host's claims on paged leftovers | model_evict.HOST_IDLE_S, LEFTOVER_AGAIN_S |
| `park_bind_after_s` | 120 | a new process is stopped, not parked, until its run is bound | run_check.BIND_AFTER_S |
| `park_refused_s` | 3600 | a refused park is not tried again | run_check.PARK_REFUSED_S |
| `keeper_reevicted_within_s`, `keeper_retry_unloaded_s` | 600, 120 | the keeper's back-off | resident.REEVICTED_WITHIN_S, RETRY_UNLOADED_S |
| `keeper_penalty_halving_s`, `keeper_settle_s` | 7200, 600 | the keeper's AIMD penalty | resident.PENALTY_HALVING_S, SETTLE_S |
| `keeper_margin_window_s`, `keeper_margin_bucket_s` | 21600, 600 | the working margin's peak window | resident.MARGIN_WINDOW_S, MARGIN_BUCKET_S |
| `keeper_start_hold_s`, `keeper_first_beat_wait_s` | 600, 120 | embedding waits for the keeper after a start | resident.START_HOLD_S, FIRST_BEAT_WAIT_S |
| `at_rest_s` | 10 | a model's size is read at rest | resident.AT_REST_S, model_load.LOAD_REST_S |
| `ahead_every_s`, `ahead_fast_s`, `ahead_slow_s`, `ahead_for_s` | 0.5, 10, 2, 60 | the question's load ahead | question_card.AHEAD_* |
| `card_unload_retry_s`, `card_watch_every_s` | 2, 1 | the question card's give-back and watch | question_card.UNLOAD_RETRY_S, WATCH_EVERY_S |
| `twin_room_wait_s`, `twin_room_poll_s` | 15, 0.5 | a gate twin's room | gate_twin.ROOM_WAIT_S, ROOM_POLL_S |
| `mode_answer_wait_s`, `mode_room_poll_s`, `mode_wake_s` | 120, 5, 0.25 | the mode switch (W1) | worker_models.MODE_* |
| `behind_grace_s` | 60 | a caller behind a load goes on | model_load.BEHIND_GRACE_S |

`resident.AT_REST_S` and `model_load.LOAD_REST_S` are one figure today, kept in step by a comment. They
become one key.

## 5. What it changes, by test

| rule | test |
|---|---|
| one table | rerankers are tier 2; the keeper's budget, the question card and the room order read `TIER_OF` and nothing else |
| B2 | query mode: a corpus encoder's load does not unload or park the 35B; it pages within the floor or is deferred, its line naming the 35B kept. A preload of a tier-2 model takes nothing from tier 1. A question pre-empts |
| moves first | it never unloads while a park or page covers the need; it picks the cheaper of park and page per model; a parkable load is never given a page |
| order | the models not needed soon go before any needed soon; among those not needed, the lowest H; among the needed, the cheapest cold cost first; query mode with only the 35B left: it goes, last, for a question that needs the room |
| GreedyDual-Size | L rises to the victim's H; a model used after the rise ranks above one idle since before it |
| needed soon | embed mode: a full collection's encoder with no backlog goes before one with a backlog; custom mode unions both |
| costs | a measured cost is read from `model_costs.json`; an unmeasured one is estimated and the line says so |
| every path | `free_card`, `_lru_room`, the spec 3/4 room, `give_back_to_embedders` and `host_claims` follow `plan`'s order; no module but room_order sorts victims (a source scan) |
| the selection | query mode preloads only the last question's collections' query encoders and rerankers; none before the first question; the next question replaces it; it follows a rename and ends with a forget |
| the incident | 12-23's sequence replayed: the 35B is loaded at the switch, and neither the in-flight corpus encoder nor bge-m3's preload unloads it |

Every pre-existing test stays green, or is changed only where it holds a rule §3 names as
replaced. Each such test change is listed in the commit.

The specification follows in the same commit: 07 §7.8's tiers, its `make_room` per mode, and
"nothing unloaded for being idle… the reclaimer's 0.95" are rewritten to the rules in force, and
the notes §3 overrides (ask-card-workflow specs 2–4, paged-or-parked:16, paging-bounded:249,
room-on-the-card:83, the model_evict docstring) each get one line pointing here.

## 6. What it does not change, and what stays open

- **The bound over the card in query mode** (§15 r4: the 12-20 copy-engine hang was paging on a
  full card). It was presented on 12-20 with no answer recorded. Today's rule stays: the host's floor
  only. It is not asked again here.
- **G1** (a fitting load takes the gate as a reader), **P1/P2**, **the speech model's park (§13 A/B)**,
  **M1**, **0054**: server or YAML work, each on the operator's word in München's session. R1 reads
  their effect through the measured costs: bge-m3's parked return is 11.8 s before G1, so R1 pages
  it (1.1 s) until G1 lands and the table is measured again.
- **Re-homing a dense model left in GTT** (§17–§20 A): a later step, which R1's cost table feeds.

## 7. Standards

GreedyDual-Size (Cao & Irani, USITS 1997) for objects that differ in size and in the cost to fetch
them again. Bélády's MIN (1966) for a known future, here only as a tie-break. Not adopted: an
optimal choice over every subset (a knapsack). It pays with many candidates, and a card holds about
ten.

## 8. Decided

- **The selection** (operator, 2026-12-23, "B"): the last question's collections, until the next question
  (§4.5).
- **Every timing configurable** (operator, the same message): §4.7.

## 9. Amendment 2026-12-25: in query mode a lower tier gives way whatever its last use

**The defect (München, 2026-12-25).** At 16:15Z the operator switched the node to query mode. For
70 minutes the keeper deferred `louise-chat-qwen3.6-35b-a3b` (24,339 MiB needed, 10,292 MiB free
under the 0.98 line). It kept "used more recently … from the horizon":
- vega-nemotron-3-embed-1b and its -figures load;
- louise-rerank-nemotron-1b;
- vega-bge-m3;
- louise-translate-madlad.

The mode asserted again at 16:21Z met the same refusal. The node loaded the 35B only after
München unloaded -figures by hand (16:24Z), and the host's floor then took two more models. The
35B then loaded in 15.1 s.

**Why.** B2 (voice-first §4, the operator, 2026-12-20) says "a tier-1 load UNLOADS tiers 2 and 3
when the card is short, never the reverse". As built (§4.3), B2 orders only what K13 and K5 have
left. K13 is the horizon, 11-16: a load that is no question's never takes a model used more
recently than the model it loads. The keeper's preload of the 35B carries the 35B's own last use as
its horizon (`resident._make_room`). That was hours ago, so every encoder or reranker touched since,
München's gate runs included, was kept from it. K5 (B3) kept those used in the last five minutes.
The tier rule never got to act.

**The rule, as §3 settles a conflict: the later word stands.** B2 is of 12-20; K13 is of 11-16. K5
(B3, 12-17) was made to keep a conversation's models from work outside the question (§10.1 there),
and the models it protects are tier 1.

> In query mode, a load that is no person's question's takes room from every model of a LOWER tier
> than its own, whatever that model's last use. K13 and K5 bind only the models of its own tier and
> above.

The constraints that are not about last use stand as they are:
- K1: pinned models;
- K2: nothing moves beside work;
- K3: a busy model goes only to a question;
- K7: the host's floor;
- K10: gate twins;
- K12: a question's own set.

In embed mode and custom mode nothing changes.

- *Pros:* the mode's chat model loads at the switch, or at the keeper's next beat, without a hand.
  The rerankers and encoders give way, as B2 says: tier 3 first, then tier 2 not needed soon, then
  tier 2 needed soon (§4.3.4).
- *Cons:* an encoder or reranker used a minute ago (a gate, a search) is unloaded for the chat
  model. The next search pays its cold load, 15–22 s. MADLAD is tier 1, the chat model's own tier,
  so it is still kept from a preload by K13 and K5. If the lower tiers alone cannot make the room,
  the 35B is still deferred and the line names MADLAD kept.

**München's second ask, a deferred warm-up retried by itself, needs no new mechanism.** The
keeper's beat already asks again for every model of its set that is not loaded
(`resident._warm_all`): the 35B was asked again each beat and refused by the same K13. With the
rule above, the next beat makes the room. No mode assertion is needed. A load that stays deferred
says so once (`t.waiting`), as before.

*Tests:* tests/test_model_evict_page.py, "B2 OVER THE HORIZON":
- the 12-25 sequence: a preload of the chat model, whose horizon is its own old use, unloads
  lower-tier encoders and rerankers used a minute ago;
- a chat model's preload still does not unload MADLAD used a minute ago;
- with only the 35B's own tier left, it is deferred;
- a busy lower-tier model still stays;
- embed mode is unchanged;
- a lower-tier load still takes nothing from a higher tier.
