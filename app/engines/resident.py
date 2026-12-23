"""Every model Ask uses preloaded on the card — A TRIAL (operator, 2026-11-08,
option A: "keep every model Ask uses resident on the card"; "The load all is
a test"), and its final rule the same day: "It applies to any collection, on
demand or all embedding preloads the model. Chat, speech, rerankers, madlad
are preloaded too, nothing is evicted only because it's idle, only if space
is claimed." Amended 2026-11-09 (operator, B): every searched collection's
QUERY encoder is preloaded whatever its embed — an `off` collection is still
searched — and its document encoder only where it embeds.

WHY. Two things took the question path's models off the card, and each cost
the first question after a pause its load: LocalAI's idle watchdog (5 min)
unloaded the chat model (~6 s), and the worker unloaded the embedders of the
collections that do not embed everything (`worker_publish._release_embedder`,
2026-10-14; `worker_publish._sweep_unheld_embedders`' IDLE_BEATS), so the first
search in gutenberg or wikipedia paid its query encoder's load. Those rules
held because the card did not fit everything; measured by the node
(München, 2026-11-07, live engine), with every model resident the B70 holds
30,267 of 32,656 MiB (92.7 %), host RAM peak 41.6 of 63.4 GB. Now NOTHING IS
UNLOADED FOR BEING IDLE: LocalAI's idle watchdog is off (3a00b65), and the
worker's two unload paths unload no model a held collection names (amended
2026-11-08).

PRELOADED, NOT PINNED: the reclaimer evicts the least-recently-used model
when space is claimed (operator 2026-11-08). LocalAI's memory reclaimer,
past `memory_reclaimer_threshold` (0.95, 9cd77b3;
deploy/vega/stage/localai_settings.py), evicts the least recently used
model it may — never a pinned one (pkg/model/watchdog.go `evictLRUModel`, at
53cd6c5, v4.11.0 and v4.12.1). Pinning the set would leave space claimed
nothing to evict: the operator's 35B loaded for an evaluation, or a corpus
encoder's load-time peak, would fail instead of evicting. So this module
pins nothing (app/engines/model_pins.py is the processing's, as it was: an embed
batch pins its encoder while it runs, operator 2026-10-23). It LOADS what
the set lacks, each through its caller's own warm — `llm.warm`,
`translate.warm`, `retrieval._warm_reranker`, `embeddings.warm_side` — or,
for speech, one minimal request; every one through
`model_load.ensure_loaded`, bounded by the model's load bound, one at a
time, on one thread (`_warm_all`), never inside a transaction.

A LOAD THAT CANNOT STAY IS NOT MADE: two guards, so the keeper never thrashes
against the reclaimer.
- THE ROOM CHECK (`room`): a model not loaded is loaded only if its last
  known size (`model_load.size_vram`, LocalAI's `/system` `size_vram` as
  app/engines/gpu_models.py reads it, remembered per model; never seen: allowed)
  fits under threshold × total − used — the card as its driver counts it,
  read by the GPU probe (app/engines/gpu_probe.py through app/engines/gpu_memory.py's
  query; the worker has no card of its own, invariant 7), the threshold
  read from LocalAI's `GET /api/settings` (`memory_reclaimer_threshold`,
  else DEFAULT_THRESHOLD). Where it does not fit, THE ROOM IS MADE BY THE
  OLDEST REAL USE (operator, 2026-11-16: "some embedders have not been used
  in a long time; those ones shall always be evincted instead of the ones
  that are actively used"; app/engines/model_evict.py): the unpinned models whose
  last REAL use (app/engines/model_use.py — no warm, no check) is older than this
  model's own are unloaded, oldest first, until it fits; never one used
  more recently, so a preload never evicts what is in use (the MADLAD
  thrash of 2026-11-16: the reclaimer, counting this keeper's warms and the
  run check's texts as use, took MADLAD 9 times out of 10 minutes after its
  use, and this keeper loaded it back). Where even those would not make
  the room, nothing is unloaded and it waits, said once: "X stays
  unloaded: the card has room for it only after space is given back". A
  card or a setting that cannot be read decides nothing: the load is made.
  THIS CHANGES THE RULE OF 2026-11-08 ("preloaded, not pinned: the
  reclaimer evicts the least-recently-used model") where the reclaimer's
  LRU is not the true one: Louise chooses the victim, by true use, before
  the reclaimer has to; the reclaimer still acts on growth past its line.
- THE BACK-OFF (`_due`): a model this keeper loaded found off the card again
  within REEVICTED_WITHIN_S is not loaded again for 10 min, then 20, 40 …,
  capped at BACKOFF_CAP_S, and said each time with the model's tier; one
  that stayed longer than that starts the count again.
  NOT FOR AN UNLOAD LOUISE MADE ITSELF (2026-11-25, app/engines/own_unloads.py): a
  question that took the card, a load's room, a change of mode, a gate's
  twin. Those are in the node's own record, read here; the back-off and the
  penalty below are feedback on what the RECLAIMER evicts, and a question
  ten minutes after a load cost the budget 8,880 MiB for two hours.

THE BUDGET — WHAT IS PRELOADED AT ALL (`plan`; the defect it fixes, measured
by the node, 2026-11-08 03:25). The room check judges one load against the
card as it is, and every load passed it ("needs 1,113 MiB, 8,572 MiB free
under the 0.95 line"). But this keeper preloaded EVERY model of the set, and
once the operator put every collection on on-demand the set itself was
larger than the card holds with its working memory: 11 models, 28.3–28.5 GB
resident on the 32.7 GB B70, and the others' load-time and compute peaks
took the card past the reclaimer's line (0.95 ≈ 31.0 GB): "Memory usage
exceeds threshold, evicting LRU backend usage_percent=95.9/95.3/95.2"
evicted vega-medcpt-query, silero, omnivoice and the chat model while not
busy; one question then paid two chat cold starts of 11–15 s, and the
back-off backed off the chat itself. So the set is fitted to a budget
first, which the system decides (RULE 2: no list typed):

    budget = threshold × total − the growth measured − the shared context budget − the eviction penalty

  TWO BUDGETS (operator, 2026-11-24): this one is for WEIGHTS, and the shared
  context budget is kept beside it (`shared_context`, CONTEXTS_AT_ONCE): a
  model loaded with `context_on_demand` counts here at its weights alone.

  and the set is counted AT REST: each model at the bytes its load left it
  holding, before a request grows its buffers.

- AT REST AND LARGEST (`_size`, `_rest_size`): per model, the fewest and
  the most bytes LocalAI's `/system` gave as its `size_vram`, a reading
  under REST_FLOOR of the largest being no rest — the model was partly off
  the card (2026-11-09) — (as
  app/engines/gpu_models.py reads it: the driver's per-process count, compute
  buffers included), from this process's readings and the file's
  (`state/resident-budget.json`, so a restart keeps them). The budget sums
  the AT-REST sizes; the room check reads the largest, as it did.
- THE MARGIN IS THE GROWTH, MEASURED (`_remember`): each beat, the card's
  count (the GPU probe, as `room` reads it) minus the at-rest sizes of every
  model LocalAI lists loaded (`/system` read before and after the card, a
  model in either counted once by its backend pid) — so what requests grow
  on the card, a load in flight (LocalAI lists a model only once loaded),
  the driver's buffers and a program outside LocalAI are what it measures.
  Its peak per MARGIN_BUCKET_S is kept in the file for MARGIN_WINDOW_S
  (6 h); the margin is the peak of the window. No sample while this
  keeper's own load runs (that model is counted in the budget already),
  nor for SETTLE_S after the node resumes (a benchmark window's exit empties
  and refills the card, 2026-11-23), nor where a runner gives no per-model
  sizes. Nothing measured in the
  window: DEFAULT_MARGIN, 3.0 GiB — the node's night: ~28.4 GB at rest
  with 11 models, and the reclaimer read 95.9 % of 32.7 GB = 31.36 GB,
  ~2.96 GB of growth. With it, that night's set (28.4 + 3.0 > 31.0 GB)
  drops its lowest tier, MADLAD, and the rest stays. (A model rebuilt under
  the same name: its largest size in the file errs high, the room check's
  side of caution; its at-rest size errs low if it grew, and the margin
  then measures the difference as growth.)
- THE EVICTION PENALTY — FEEDBACK (`_penalize`; an AIMD controller, the
  shape of TCP's congestion control, RFC 5681, as the scheduler's re-index
  probe is, docs/notes/scheduling.md §11): a beat samples the card
  once a minute and can miss a 500 ms spike the reclaimer sees. The
  reclaimer's eviction is the loss signal: a model this keeper preloaded
  found off the card again within REEVICTED_WITHIN_S of its load (the
  back-off's own detection, `_due`) adds its at-rest size to a penalty on
  the margin, at once; the penalty HALVES after each PENALTY_HALVING_S
  (2 h) without another such eviction. Kept in the file; said ("the budget
  shrank by N MiB: X was evicted M min after its load") and shown.
- A MODEL ON ANOTHER CARD COSTS THIS ONE NOTHING (docs/notes/stt-on-igpu.md,
  2026-11-11: speech to text on the processor's integrated Radeon, served by
  the same LocalAI). LocalAI's `size_vram` is the driver's per-process
  count on whatever card the backend holds, so an iGPU model's bytes would
  be counted against the B70's budget, and subtracted from the B70's count
  in the margin's sample. The GPU probe gives each process's pid as its own
  namespace numbers it (`ns_pid`, = `/system`'s backend pid): a model whose
  backend holds memory on another card and none on this one is remembered
  ON ANOTHER CARD (`Memory.elsewhere`, in the file) — counted at 0, left out
  of the margin's sum, never room-checked — until it is seen on this card.
  A probe that gives no `ns_pid` (one deploy behind) tells nothing apart:
  every model counts as before.
- THE SET IS FILLED BY PRIORITY, highest first, each model at its at-rest
  size (one seen only at its largest: at that, on the side of caution); a
  model seen loaded holding no VRAM (on the CPU) costs 0 and always fits.
  The order is a PRIOR that use then refines (the node, 2026-11-08: three
  questions in 24 h, all probes; MADLAD on no question's path, only in
  warm-up):
    1. chat, rerankers, speech (text to speech, then speech to text and
       voice activity) — the answer's own models;
    2. QUERY encoders — on every search; a symmetric space's one encoder
       is its query encoder;
    3. DOCUMENT encoders that differ from their query encoder (pubmed's
       medcpt-article) — needed only to embed on demand;
    4. the translation model (MADLAD), last.
  Within a tier the most recently used first, from what the node already
  keeps (node_state `encoder_use`: each encoder's requests, and the
  translation model's, app/engines/translate.py `_touch`); never used, after the
  used and THE SMALLER FIRST, so more of the tier fits. The fill is
  first-fit: a model that does not fit is passed over and a smaller one
  below may take what is left, so a lower tier only ever takes what the
  tiers above it left — tier 1 is never pushed out by another. The LOADS
  run in the same order (`_warm_all` takes them by rank): after a boot the
  question path is warm first, chat first, and MADLAD is never first.
- IN QUERY MODE THE TRANSLATION MODEL IS PRELOADED OVER THE CARD
  (operator, 2026-12-08: "pre load MADLAD in query mode and page it
  eventually"). The mode's 35B leaves no room in the budget for MADLAD,
  which every Quality search asks: left out, each question paid its cold
  load. Placed past the budget (`Placed.over`, `OVER_THE_CARD_IN_QUERY_MODE`),
  it takes room from nobody — `taken` does not count it — and its load is
  made ONLY by paging (`model_evict.make_room(page_only=True)`): never an
  unload, never beside work, never past the host's floor; where it cannot
  page it stays unloaded until it can. The chat model is never over.
- A MODEL NEVER SEEN counts at the MEDIAN of the set's known sizes rather
  than being left out until seen: left out, a model LocalAI has not served
  since the file began would never be preloaded, and its first question
  would pay the load this keeper exists for; at the median it is placed
  like a typical model of the set, neither taking the whole budget nor
  slipping in free, and its first load corrects it. With no size known at
  all it counts at nothing, and the plan is made again before each load,
  so a node with nothing on its card learns the sizes one load at a time.
- OUT OF THE BUDGET is not preloaded: the model loads at its first request,
  through that request's own warm as before, and then follows the
  reclaimer's LRU, as an `off` collection's document encoder does. Said once per
  change ("not preloaded — the budget is N MiB (the 0.95 line M MiB −
  margin K MiB, measured over 6 h) …") and by `louise node resident show`.
- THE BUDGET UNLOADS NOTHING (operator: "nothing is evicted only because
  it's idle, only if space is claimed"): it decides what is preloaded and
  re-warmed, never what goes. The room check and the back-off are as they
  were, guarding each load.
- The card's total is kept in the file too: a probe that stops answering
  stops the margin's samples, not the budget. A card never read gives no
  budget, and the set is preloaded as before.

THE SET IS THE SYSTEM'S (CLAUDE.md RULE 2), never a list typed — `wanted`,
from the resolutions the question path itself uses:
- the chat model: CHAT_URL / CHAT_MODEL, in LocalAI's dialect (llm.warm's
  condition);
- the translation model (MADLAD): TRANSLATE_URL / TRANSLATE_MODEL;
- each served collection's reranker that names its model
  (`collections.reranker_for`; RERANK_URL names none);
- each served collection's ENCODERS — the document model and the query
  model (`embeddings._side`) — where its embed mode, as the worker applies
  it (the Library's override, else the file), is on-demand, all or p2p
  (`collections.EMBEDDING_MODES`); `off` is not preloaded: its query
  encoder loads at its first search and stays until space is claimed. A
  switch to `off` drops it from the set at once (`forget`), unloading
  nothing;
- the speech models, `[speech]` stt_model, vad_model and tts_model, on the
  node's model server (app/ask/voice.py `settings` and `server`).
IN EMBED MODE THE SET IS THE EMBEDDERS (operator, 2026-12-17, verbatim: "In
embed mode chat related models shall not even be preloaded; only embedders
belonging to collections with an "all" embedding profile enabled shall be
preloaded"): the document encoder of each served collection embedding `all`,
where the node embeds — nothing else, whenever it was last used (the 30
minutes of 2026-12-02 "C" no longer decide a preload). Ask's models load
when a question asks for them, late (app/engines/model_evict.py `late_s`), and give
the card back to the embedders when it is over (`give_back_to_embedders`).
SERVED is the worker's: a collection its boot check did not refuse and
`node pause <collection>` has not paused. `node freeze` keeps it served.
The keeper beats every SETTLE_BEAT_S on a thread of its own, so a long run
check on the settle thread never delays a preload.

THE SWITCHES, Tier 2 (invariant 10), platform.toml, both true by default:

    [models]
    keep_ask_resident = true   # chat, translation, rerankers, encoders
    preload_speech = true      # the [speech] models

False: that part is not preloaded. Nothing is unloaded for being idle
whatever they say (the operator's rule is not the trial's). Shown by
`louise node resident show`; no dialog (RULE 2).

THE NODE'S MODE WINS. Paused or seed-only — the node's own, or a profile's
`mode` (the stricter wins, node_state.runs) — is "the node suspended because
the operator needs the GPU" (operator, 2026-10-23): nothing is preloaded,
and nothing is unloaded either. Running and acquire-only preload: acquire-
only embeds nothing for the corpus but serves every search, and a profile
never limits a query — in the quiet windows "downloads, seeding and
searches go on" and "the searches it serves run at full speed"
(docs/notes/node-profiles-design.md decision 6).

THE STANDARD ALTERNATIVE (CLAUDE.md, "Do not reinvent the wheel"): LocalAI's
own preload (`LOAD_TO_MEMORY`, the models loaded at its start). It is a list
the operator writes and keeps in step with the collections by hand (RULE 2),
it follows neither an embed mode nor the node's mode, it loads once — a
model the reclaimer evicts stays off until a request — and it is skipped
without a word under `max_active_backends = 1` (localai-bugs.md B5). It
pays once the set stops changing with the collections and a reload after
an eviction is no longer wanted.

THE BUDGET'S STANDARD: a knapsack-style admission by priority — items
placed highest priority first against a capacity, each by its size — the
shape of Ollama's scheduler, which reserves a model's estimated VRAM before
it loads it (server/sched.go). The alternative is LocalAI's own eviction,
made size-aware: today its reclaimer evicts the least recently used model
once the card is past the threshold, after the fact and blind to what the
model is for (pkg/model/watchdog.go `evictLRUModel`). Adopting it would
take an upstream change — a priority each model's YAML declares, the
eviction by priority before recency, and a load admitted by its expected
size before it starts — and this budget could then go. It would pay once
programs other than Louise load models on the card, since only LocalAI
sees every load.
"""
from __future__ import annotations

import json
import os
import statistics
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from app.engines import model_pins
from . import room_timings

#: the node modes (node_state.MODE_RUNS) under which the set is preloaded
PRELOADING_MODES = frozenset({"running", "acquire-only"})
ASK, SPEECH = "keep_ask_resident", "preload_speech"
#: the roles a collection's embed mode decides (`forget`)
ENCODER_ROLES = frozenset({"query encoder", "encoder"})
#: IN EMBED MODE, the one embed mode whose document encoder is preloaded
#: (operator, 2026-12-17: "only embedders belonging to collections with an
#: "all" embedding profile enabled shall be preloaded"); `wanted`
EMBEDDERS_ONLY_MODE = "all"
#: what the keeper says of the rest of Ask in embed mode (`show`, the web's warm-up)
EMBEDDERS_ONLY_WHY = ("the node is in embed mode: only the embedders of the collections embedding all are "
                      "preloaded; Ask's models load when a question asks for them, late (operator, 2026-12-17)")
#: one speech warm: a tenth of a second of silence, 16 kHz
_SILENCE = 1600
#: the reclaimer's line when LocalAI's settings do not say: the node's
#: (deploy/vega/stage/localai_settings.py, operator 2026-11-08)
DEFAULT_THRESHOLD = 0.95
#: the bound on one `GET /api/settings` (a beat's room check)
SETTINGS_TIMEOUT_S = 2.0
#: a model this keeper loaded, off the card again this soon: space is claimed
REEVICTED_WITHIN_S = 600.0
#: a warm that left its model unloaded (refused for room, or failed without
#: raising) is tried again after this, with no back-off and no penalty
RETRY_UNLOADED_S = 120.0
#: the keeper's clock and the record's are read a moment apart
OWN_UNLOAD_SLACK_S = 5.0
#: the first back-off after a repeat eviction, doubled each time, and its cap
BACKOFF_FIRST_S = 600.0
BACKOFF_CAP_S = 7200.0
MIB = 1 << 20
#: the working margin — the growth over the at-rest sizes — while nothing is
#: measured in the window: the node, 2026-11-08, ~28.4 GB at rest with 11
#: models, the reclaimer reading 95.9 % of 32.7 GB = 31.36 GB: ~2.96 GB grown
DEFAULT_MARGIN = 3072 * MIB
#: THE WORKING MEMORY'S RESERVE (operator, 2026-11-23, B: "Whats left are
#: models and weights"): the budget counts the models at rest, their weights,
#: and never less than this is kept free under the line for what requests
#: grow (contexts made on demand, KV and compute buffers), however quiet the
#: margin's window was. A quiet 6 h measured a margin of 0, the budget filled
#: the card to the reclaimer's line, and the next burst evicted an idle model.
#: The size is the peak context held at once by the models running in the same
#: second, 3,262 MiB (docs/notes/shared-context.md §2, the card record of
#: 2026-11-10/11); a margin measured above it counts instead
CONTEXT_RESERVE = 3262 * MIB
#: TWO BUDGETS (operator, 2026-11-24: "I meant separate 'models and weights'
#: from the context, because we use a 'shared' context and it has to be
#: considered in a separated budget"). A model loaded with `context_on_demand`
#: makes its context per request and gives it back: the card's free memory is
#: the pool every such model draws on. So such a model counts in the WEIGHTS
#: budget at its weights alone, and the SHARED CONTEXT BUDGET is kept free
#: beside it: the contexts of the CONTEXTS_AT_ONCE largest such models of the
#: set, never less than CONTEXT_RESERVE. Two at once: the card record of
#: 2026-11-10/11 had two corpus encoders running in the same second 21.7 % of
#: the day and three or more 0.16 % (docs/notes/shared-context.md §2)
CONTEXTS_AT_ONCE = 2
#: an on-demand model idles at its WEIGHTS: 0.48, 0.57 and 0.47 of its running
#: size on the three measured (qwen3-embedding-4b 2,737 of 5,685 MiB,
#: nemotron-3-embed-1b 2,512 of 4,404, bge-m3 621 of 1,335; München, 11-12 and
#: 11-23), under REST_FLOOR by design. A reading under this share of the
#: largest is a model partly off the card, not its weights
ON_DEMAND_REST_FLOOR = 0.3
#: the eviction penalty halves after each this long without another eviction
PENALTY_HALVING_S = 2 * 3600.0
#: A READING BELOW THIS SHARE OF THE MODEL'S LARGEST IS NOT "AT REST" — the
#: model was partly off the card (München, 2026-11-09: xe moves an
#: overcommitted card's buffers to host RAM, and LocalAI's `size_vram` then
#: reads what is left: Nemotron 31 of 4,404 MiB, MADLAD 2,671 of 8,005,
#: omnivoice 1,003 of 2,676, dar-legal-it 1,667 of 8,237). Counted at those,
#: the budget admitted 8 GB it did not have, and the "margin" read the
#: missing 12.5–17.5 GB as growth. Every reading taken with the model whole
#: was 0.75–1.0 of its largest (chat 0.79, qwen3-4b 0.91, bge-m3 0.90,
#: medcpt-query 0.75, rerank-bge 0.84, rerank-medcpt and medcpt-article
#: 1.0), every partial one 0.007–0.38: half separates them on both sides.
REST_FLOOR = 0.5            # = app/engines/model_load.py REST_FLOOR, where the readings are taken
#: the margin's samples are kept under this basis; peaks of another (the
#: at-rest sizes before REST_FLOOR) are dropped when the file is read
MARGIN_BASIS = 3            # 3 (2026-11-25): peaks sampled against the fewest-reading rests are dropped
#: THE AT-REST SIZES ARE KEPT UNDER THIS BASIS, and those of another are
#: dropped when the file is read. 2 (2026-11-25): a model that keeps its
#: context rests at what its LOAD left (`_rest_size`); until then at the
#: fewest reading over REST_FLOOR, which a card the driver pages lowers for
#: ever (the 35B counted 13,275 of 21,449 MiB). A dropped size is learnt
#: again — from the model's next load, or from a reading taken while the
#: card holds everything whole — and counts at the largest until then
REST_BASIS = 2
#: AFTER A RESUME THE CARD IS NOT YET LOUISE'S (2026-11-23): phase 4's exit
#: emptied the card, resumed the node, and reloaded the live set; 9 s after its
#: 35B container exited, the first beat read a margin of 16,759 MiB, and the
#: budget fell from 31,020 to 14,262 MiB for the window's 6 h, five encoders
#: out of it. No margin sample this long after the node turns from a mode that
#: preloads nothing to one that does (one bucket: the next one is its own)
SETTLE_S = 600.0
#: the margin is the peak of the samples this recent (restarts included)
MARGIN_WINDOW_S = 6 * 3600.0
#: one peak kept per this many seconds of the window
MARGIN_BUCKET_S = 600.0
#: the budget's priority by role: (tier, place within the tier); a model of
#: several roles takes the first of them (`tier_of`)
#: AT REST (docs/notes/ask-card-workflow.md spec 1, operator 2026-11-09): chat,
#: the translation model, text to speech, the rerankers, in that order; speech
#: to text and voice activity run on the CPU and cost the card nothing. The
#: translation model was the last tier (2026-11-08) and the reclaimer's LRU
#: then took it mid-question: 5.5–15.2 s cold loads per Italian Ask.
TIER_OF: dict[str, tuple[int, int]] = {
    "chat": (1, 0), "translation": (1, 1), "text to speech": (1, 2), "speech to text": (1, 3),
    "voice activity": (1, 4), "query encoder": (2, 0), "reranker": (2, 1), "encoder": (3, 0)}
#: THE ONE TIER TABLE (B2, voice-first §4; docs/notes/room-order.md §4.2, 2026-12-23): the keeper's
#: budget, the question card's roles (`QUESTION_ROLES`) and the room's order (app/engines/room_order.py)
#: read it. The rerankers are tier 2, beside the query encoders they follow (they were tier 1)
TIERS = {1: "chat, translation and speech", 2: "query encoders and rerankers",
         3: "document encoders and every other model"}
#: THE ROLES A PERSON'S QUESTION USES: tiers 1 and 2
QUESTION_ROLES = frozenset(role for role, (tier, _place) in TIER_OF.items() if tier <= 2)
#: PRELOADED OVER THE CARD, TO BE PAGED, IN QUERY MODE (operator, 2026-12-08:
#: "pre load MADLAD in query mode and page it eventually"). In query mode the
#: 35B takes the card's budget, and the translation model was "not preloaded":
#: every question after a quiet spell paid its cold load on the language step
#: (8.5 s on 11-09; 32.7 s in embed mode). Query mode pages instead of
#: unloading (`model_evict.rule`, operator 2026-11-25, "A for paging"), so a
#: model of these roles the budget does not hold is preloaded all the same,
#: over the card: its bytes are taken from nobody in the budget (every model
#: below it is placed as before), its load is made ONLY by paging
#: (`model_evict.make_room(page_only=True)`: never by unloading another, never
#: beside work, never past the host's floor), and the driver pages its idle
#: memory to the host when the card needs the room. Never the chat model,
#: whose room is its own (`plan`).
OVER_THE_CARD_IN_QUERY_MODE = frozenset({"translation"})


@dataclass(frozen=True)
class Switches:
    ask: bool = True
    speech: bool = True
    #: the platform file did not load: the last good reading (else the defaults) is used
    error: str | None = None

    def on(self, switch: str) -> bool:
        return self.ask if switch == ASK else self.speech


@dataclass(frozen=True)
class Resident:
    """One model of the set: where, what for, for which collections."""
    server: str
    model: str
    roles: tuple[str, ...]
    collections: tuple[str, ...] = ()
    switch: str = ASK
    warm: Callable[[], object] | None = field(default=None, compare=False, repr=False)

    @property
    def key(self) -> tuple[str, str]:
        return (self.server, self.model)

    def says(self) -> str:
        """"query encoder, encoder (gutenberg, wikipedia)"."""
        return ", ".join(self.roles) + (f" ({', '.join(self.collections)})" if self.collections else "")


@dataclass(frozen=True)
class Room:
    """What a load would take and what the card leaves under the line."""
    needs: int                 # bytes: the model's last known size
    free: int                  # bytes: threshold × total − used (negative: past the line)
    threshold: float

    @property
    def fits(self) -> bool:
        return self.needs <= self.free

    def says(self) -> str:
        return (f"needs {self.needs // MIB:,} MiB, {max(0, self.free) // MIB:,} MiB free under "
                f"the {self.threshold:.2f} line")


@dataclass
class _Track:
    """One model's preload history in this process."""
    warmed_at: float | None = None      # `_now()` when this keeper last loaded it
    strikes: int = 0                    # repeat evictions in a row
    next_try: float = 0.0               # not loaded again before this `_now()`
    waiting: bool = False               # "stays unloaded" said, until it fits
    fails: int = 0                      # warms in a row that left it unloaded (`_warm_all`)


_lock = threading.Lock()
_last_switches = Switches()
#: the last beat's set by key — what the loads behind it may still load
_last: dict[tuple[str, str], Resident] = {}
#: per model of the set: its loads, repeat evictions and wait for room
_track: dict[tuple[str, str], _Track] = {}
#: why the last beat preloaded nothing, said once
_last_why: str | None = None
_warm_thread: threading.Thread | None = None
_say: Callable[[str, str], None] = model_pins.node_event
#: the back-off's clock (tests move it)
_now: Callable[[], float] = time.monotonic
#: the budget's clock — the margin's window outlives the process (tests move it)
_wall: Callable[[], float] = time.time
#: the budget's memory as this process holds it (`_memory_now`), None until read
_memory: "Memory | None" = None
#: the models the event log last said are out of the budget
_out_said: frozenset[tuple[str, str]] = frozenset()
#: the models the event log last said are preloaded over the card
_over_card_said: frozenset[tuple[str, str]] = frozenset()
#: a write of the memory that failed, said once
_write_failed = False


def set_log(fn: Callable[[str, str], None]) -> None:
    """`fn(level, text)`; tests capture it."""
    global _say
    _say = fn


def reset() -> None:
    """Forget the last beat, every model's history and the budget's memory
    as this process holds it — the file stays, as a restart finds it (tests)."""
    global _last, _last_why, _last_switches, _memory, _out_said, _over_card_said, _write_failed, _orphans_at, _pids_seen
    global _over_said
    with _lock:
        _over_said = None
        _reclaimer_seen.clear()
        _reclaimer_failed.clear()
        _park_floor_seen.clear()
        _park_floor_failed.clear()
        _settings_hold.clear()
        _pids_seen = (frozenset(), frozenset())
        _last, _last_why, _last_switches = {}, None, Switches()
        _track.clear()
        _memory, _out_said, _over_card_said, _write_failed = None, frozenset(), frozenset(), False
        _orphans_at = None
        _rested.clear()
    global _first_beat, _last_beat_wall
    _first_beat = None
    _last_beat_wall = None
    try:
        from app.engines import model_evict
        model_evict._left_at.clear()         # what the eviction stopped for the host, with the keeper's own state
    except Exception:   # noqa: BLE001
        pass


def switches() -> Switches:
    """`[models] keep_ask_resident` and `preload_speech`, through the node's
    one reader of platform.toml (`platform_config.load`); a file that does
    not load keeps the last good reading, and says why."""
    global _last_switches
    from app.store import platform_config
    try:
        m = platform_config.load().models
    except Exception as e:   # noqa: BLE001 — a broken file never changes what is held
        with _lock:
            last = _last_switches
        return Switches(last.ask, last.speech, f"{platform_config.platform_path()} does not load "
                                               f"({type(e).__name__}: {str(e)[:200]}); the last reading kept")
    got = Switches(bool(m.keep_ask_resident), bool(m.preload_speech))
    with _lock:
        _last_switches = got
    return got


def current() -> list[Resident]:
    """The set as the last beat resolved it (app/ask/question_card.py frees the
    card of its document encoders when a question starts)."""
    with _lock:
        return list(_last.values())


def selected() -> set[str] | None:
    """THE COLLECTIONS WHOSE MODELS ARE PRELOADED FOR A QUESTION, IN QUERY MODE
    (operator, 2026-12-23: "in query mode only the embedders belonging to the
    selected collections are supposed to be loaded before the query"; the
    same day, "B": the selection is the LAST question's, until the next one;
    docs/notes/room-order.md §4.5): the collections the last question
    searched (node_state.last_question_scope), empty before the first — the
    first question loads its own (question_card.load_ahead). None outside
    query mode (every served collection, as before). Unreadable: empty —
    nothing is preloaded on a guess."""
    from app.engines import model_evict
    if not model_evict.query_mode():
        return None
    try:
        from app.store import node_state
        return node_state.last_question_scope() or set()
    except Exception:   # noqa: BLE001 — unread: nothing preloaded for it
        return set()


def wanted(served: Iterable[Any], *, embed_mode: Callable[[Any], str],
           sw: Switches | None = None, embeds: bool = True,
           embedders_only: bool | None = None, searched: set[str] | None = None) -> list[Resident]:
    """THE resident set, in the order a question meets its models; one entry
    per (server, model), its roles and collections merged. `served`: the
    collections searched; `embed_mode(c)`: the mode the worker applies;
    `embeds`: whether the node, in its run mode, embeds anything at all
    (`node_embeds`) — where it does not (query mode, acquire-only) no
    DOCUMENT encoder is in the set: the node, 2026-11-25, preloaded
    vega-medcpt-article-ov "for resident encoder (pubmed)" in query mode,
    onto a card already over its line, for work the mode does not do. A
    collection's query encoder is in the set either way — but in embed mode.

    `searched`: in QUERY MODE, the collections the last question searched
    (`selected`): only their query encoders, document encoders and rerankers
    are in the set; None, every served collection's.

    `embedders_only`: whether the node is in EMBED mode (None reads it,
    `model_evict.embed_mode`). There THE SET IS THE EMBEDDERS (operator,
    2026-12-17, verbatim: "In embed mode chat related models shall not even
    be preloaded; only embedders belonging to collections with an "all"
    embedding profile enabled shall be preloaded"): the document encoder of
    each served collection whose embed mode, as the worker applies it, is
    `all` — where the node embeds at all — and nothing else: no chat, no
    translation, no reranker, no query-only encoder, no speech. They load
    when a question asks for them, late (`EMBEDDERS_ONLY_WHY`)."""
    from app.engines import collections as collections_mod, embeddings, llm, model_load, translate
    from app.store import config
    from app.ask import retrieval
    sw = sw or switches()
    if embedders_only is None:
        from app.engines import model_evict
        embedders_only = model_evict.embed_mode()
    found: dict[tuple[str, str], Resident] = {}

    def add(url: str | None, model: str | None, role: str, collection: str | None,
            warm: Callable[[], object] | None, switch: str = ASK) -> None:
        if not url or not model:
            return
        key = (model_load.server_of(url), model)
        got = found.get(key)
        if got is None:
            found[key] = Resident(key[0], model, (role,), (collection,) if collection else (), switch, warm)
            return
        roles = got.roles + ((role,) if role not in got.roles else ())
        names = got.collections + ((collection,) if collection and collection not in got.collections else ())
        found[key] = Resident(got.server, model, roles, names, got.switch, got.warm or warm)

    if embedders_only:
        if not sw.ask or not embeds:
            return []
        for c in served:
            try:
                mode = embed_mode(c)
            except Exception:   # noqa: BLE001 — the file's word then
                mode = c.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE
            if mode != EMBEDDERS_ONLY_MODE:
                continue
            try:
                recipe = collections_mod.recipe_for(c)
            except Exception:   # noqa: BLE001 — no encoder declared: none to hold
                recipe = None
            if recipe is not None and getattr(recipe, "model", None):
                add(recipe.url, recipe.model, "encoder", c.name,
                    lambda c=c, r=recipe: embeddings.warm_side(c, query=False, recipe=r))
        return list(found.values())
    if sw.ask:
        if config.TRANSLATE_URL and config.TRANSLATE_MODEL:
            add(config.TRANSLATE_URL, config.TRANSLATE_MODEL, "translation", None, translate.warm)
        for c in served:
            if searched is not None and c.name not in searched:
                continue                    # not the last question's: loads when a question asks
            try:
                mode = embed_mode(c)
            except Exception:   # noqa: BLE001 — the file's word then
                mode = c.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE
            try:
                recipe = collections_mod.recipe_for(c)
            except Exception:   # noqa: BLE001 — no encoder declared: none to hold
                recipe = None
            if recipe is not None and getattr(recipe, "model", None):
                # EVERY SEARCHED COLLECTION'S QUERY ENCODER, whatever its embed
                # (operator, 2026-11-09, B: an `off` collection is still
                # searched, and each search of gutenberg paid qwen3-4b's 7.5 s
                # load); the document encoder only where it embeds
                q = embeddings._side(recipe, True)
                add(q.url, q.model, "query encoder", c.name,
                    lambda c=c, r=recipe: embeddings.warm_side(c, query=True, recipe=r))
                if embeds and mode in collections_mod.EMBEDDING_MODES:
                    add(recipe.url, recipe.model, "encoder", c.name,
                        lambda c=c, r=recipe: embeddings.warm_side(c, query=False, recipe=r))
            r = collections_mod.reranker_for(c)
            if r is not None and r.model:
                add(r.url, r.model, "reranker", c.name, lambda r=r: retrieval._warm_reranker(r))
        if config.CHAT_API == "openai" and config.CHAT_URL and config.CHAT_MODEL:
            add(config.CHAT_URL, config.CHAT_MODEL, "chat", None, llm.warm)
    if sw.speech:
        from app.ask import voice
        s = voice.settings_or_none()
        url = voice.server()
        for role, model, kind in (("speech to text", s.stt_model, "stt"),
                                  ("voice activity", s.vad_model, "vad"),
                                  ("text to speech", s.tts_model, "tts")):
            if url and model:
                add(url, model, role, None, _speech_warm(url, model, kind, role), SPEECH)
    return list(found.values())


def _speech_warm(server: str, model: str, kind: str, role: str) -> Callable[[], object]:
    """The speech models have no warm of their own (app/ask/speech.py and
    app/ask/transcribe.py load on the reader's first sentence or clip): one
    minimal request of the model's kind, through `ensure_loaded`."""
    def send(bound_s: float):
        from app.engines import httpc
        if kind == "tts":
            return httpc.post(f"{server}/v1/audio/speech", json={"model": model, "input": "OK"},
                              timeout=bound_s)
        if kind == "vad":
            return httpc.post(f"{server}/v1/vad", json={"model": model, "audio": [0.0] * _SILENCE},
                              timeout=bound_s)
        from app.ask import transcribe
        return httpc.post(f"{server}/v1/audio/transcriptions",
                          files={"file": ("warm.wav", transcribe.wav(b"\x00\x00" * _SILENCE), "audio/wav")},
                          data={"model": model}, timeout=bound_s)

    def warm() -> object:
        from app.engines import model_load
        return model_load.ensure_loaded(server, model, send, caller=f"resident {role}", max_age_s=0.0)
    return warm


def forget(collection: str) -> list[str]:
    """`collection` was switched to `off` (`worker_publish._release_embedder`): its
    DOCUMENT encoder leaves the set now, not at the next beat, so a load
    behind the last beat does not make it — every model of the set only
    encoder roles want. Its query encoder stays: an `off` collection is
    still searched (operator, 2026-11-09, B), so a model that is anyone's
    query encoder (a symmetric space's one encoder included) is kept.
    Nothing is unloaded: it stays until space is claimed. A model another
    collection or another role still wants stays in the set. Returns the
    models dropped."""
    gone: list[str] = []
    with _lock:
        for key, r in list(_last.items()):
            if collection not in r.collections or not set(r.roles) <= ENCODER_ROLES \
                    or "query encoder" in r.roles:
                continue
            rest = tuple(n for n in r.collections if n != collection)
            if rest:
                _last[key] = Resident(r.server, r.model, r.roles, rest, r.switch, r.warm)
            else:
                del _last[key]
                _track.pop(key, None)
                gone.append(r.model)
    if gone:
        _say("info", f"resident: {', '.join(gone)} no longer preloaded — {collection}'s embed is off; "
                     f"left loaded until LocalAI needs the space")
    return gone


def _loaded(r: Resident) -> bool | None:
    """Whether the runner lists the model as loaded; None when it cannot say.
    A PARKED model (its weights in host memory, docs/notes/parking-step-2.md)
    is listed and is NOT loaded: the keeper brings it back as it loads a
    model that is not there — in the budget, with room, behind the beat — and
    its warm costs a copy (`model_load.ensure_loaded`)."""
    from app.engines import model_load
    ids = model_load.loaded_models(r.server)
    return None if ids is None else r.model in ids and r.model not in model_load.parked(r.server)


def _card() -> tuple[int, int] | None:
    """(total, used) bytes of the card the models are on, as its driver
    counts them — asked of the GPU probe (GET /gpu), which reads them with
    app/engines/gpu_memory.py's query; None when no probe is set or it cannot say.
    Of several cards, the one whose processes hold the most."""
    from app.store import config
    from app.engines import gpu
    if not config.GPU_PROBE_URL:
        return None
    try:
        devices = gpu.from_json(gpu._get_json(config.GPU_PROBE_URL.rstrip("/") + "/gpu")).devices
    except Exception:   # noqa: BLE001 — the card unread: the room check decides nothing
        return None
    _say_pushed_off(devices)
    known = [d for d in devices if d.vram_total and d.used is not None]
    if not known:
        return None
    d = max(known, key=lambda d: d.attributed)
    here = frozenset(p.ns_pid for p in d.processes if p.ns_pid is not None)
    there = frozenset(p.ns_pid for o in devices if o is not d for p in o.processes
                      if p.ns_pid is not None) - here
    global _pids_seen
    with _lock:
        _pids_seen = (here, there)
    return int(d.vram_total), int(d.used)


#: the processes last seen pushed off a card: (pdev, pid) -> what was said
_pushed_said: dict[tuple[str, int], str] = {}


def _say_pushed_off(devices) -> None:
    """A MODEL PUSHED OFF THE CARD, LOGGED (operator, 2026-12-01: "This is
    something that belongs to logging", from the System tab): once when the
    driver moves more of a process's buffers to system RAM than it keeps on
    the card (`GpuDevice.pushed_off`: the card was overcommitted; it still
    answers, slower), and once when it is back. Never raises."""
    global _pushed_said
    try:
        from types import SimpleNamespace

        from app.engines import gpu_models, model_load
        # the model a backend serves, by the pid LocalAI's `/system` last gave
        # it (`model_load._anchor`): never its loader's name ("pushed off the
        # card: ld.so", the operator, 2026-11-23), the panel's own rule
        rows = [SimpleNamespace(pid=v[0], model=model) for (_, model), v in list(model_load._anchor.items())
                if v and v[0] is not None]
        now: dict[tuple[str, int], str] = {}
        for d in devices:
            for p in d.pushed_off_processes:
                now[(d.pdev, p.pid)] = (f"{gpu_models.process_name(p, rows)} (pid {p.pid}) on {d.name or d.pdev}: "
                                        f"{p.host // MIB:,} MiB in system RAM, {p.vram // MIB:,} MiB on the card")
        with _lock:
            was, _pushed_said = _pushed_said, now
        for key in sorted(set(now) - set(was)):
            _say("warn", f"card: pushed off the card — {now[key]}; the card was overcommitted and the "
                         f"driver moved its buffers out: it still answers, slower")
        for key in sorted(set(was) - set(now)):
            _say("info", f"card: back on the card, or gone — {was[key]}")
    except Exception:   # noqa: BLE001 — a log line, never the keeper's failure
        pass


#: (backend pids on this card, backend pids on another card and not this
#: one), as the last `_card` read them — namespace pids, as `/system` gives
#: them; both empty where the probe gives none
_pids_seen: tuple[frozenset[int], frozenset[int]] = (frozenset(), frozenset())


def _elsewhere(r: "Resident") -> bool:
    """Whether `r` was last seen with its backend on another card."""
    mem = _memory_now()
    with _lock:
        return r.key in mem.elsewhere


def _threshold(server: str) -> float:
    """LocalAI's `memory_reclaimer_threshold`, from `GET /api/settings`
    (that object also carries `api_keys` and the p2p token: nothing of it
    but this number is kept or said, docs/notes/node-runbook.md), else
    DEFAULT_THRESHOLD."""
    from app.engines import httpc
    on = None
    try:
        r = httpc.get(f"{server}/api/settings", timeout=SETTINGS_TIMEOUT_S)
        body = r.json() if r.status_code == 200 else None
        v = body.get("memory_reclaimer_threshold") if isinstance(body, dict) else None
        on = body.get("memory_reclaimer_enabled") if isinstance(body, dict) else None
        floor = body.get("park_host_floor_bytes") if isinstance(body, dict) else None
        with _lock:
            # the park floor from the same answer (`_parked_follow`): None on
            # a server that has no such setting, or that omits it unset
            _park_floor_seen[server] = floor if isinstance(floor, int) and not isinstance(floor, bool) else None
    except Exception:   # noqa: BLE001 — unread: the node's line
        v = None
    # ...and whether the reclaimer is on, from the same answer: what
    # `_reclaimer_follows` holds to the rule in force, at no read of its own
    with _lock:
        _reclaimer_seen[server] = on if isinstance(on, bool) else None
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 1:
        return float(v)
    return DEFAULT_THRESHOLD


#: server -> until when (monotonic) no settings write is sent to it: one was
#: sent and never answered (app/engines/localai_reclaimer.py `NotAnswered`)
_settings_hold: dict[str, float] = {}


def _settings_held(server: str) -> bool:
    """Whether writes to `server`'s settings are held (`_settings_hold`)."""
    with _lock:
        until = _settings_hold.get(server)
        if until is not None and _now() >= until:
            del _settings_hold[server]
            until = None
    return until is not None


def _hold_settings(server: str, what: str, e: Exception) -> None:
    """A settings write that was not answered: no other is sent to `server`
    for SETTINGS_HOLD_S, said once (the reason: `NotAnswered`)."""
    from app.engines import localai_reclaimer
    with _lock:
        _settings_hold[server] = _now() + localai_reclaimer.SETTINGS_HOLD_S
    _say("warn", f"resident: {what} at {server} was not set — {e}. A settings write LocalAI does not answer "
                 f"is not sent again at each beat: it is a known fault of the server (its watchdog exists "
                 f"only for a limit of loaded models and runs no periodic check), and each repeat would "
                 f"leave one more request hanging in it. Nothing is written to its settings for "
                 f"{localai_reclaimer.SETTINGS_HOLD_S / 60:.0f} min; a restart of the worker asks again")


#: server -> LocalAI's `park_host_floor_bytes` as its last settings answer
#: gave it (None: unread, absent)
_park_floor_seen: dict[str, int | None] = {}
#: (server, floor) for which the write failed and was said: said once
_park_floor_failed: set[tuple[str, int]] = set()


def _parked_follow(servers: Iterable[str]) -> dict[str, list]:
    """PARKING, THE KEEPER'S TWO DUTIES (docs/notes/parking-step-2.md §4 B,
    §7; operator, 2026-11-25: "Do parking."). Each from readings the beat
    already took — LocalAI's settings (`_threshold`) and `/system`
    (`_remember`) — and nothing is asked while nothing is to change. Returns
    what it did; never raises.

    1. THE FLOOR. Where a loaded model says it parks (`"parks": true`: its
       file says `park: true` and the server carries the patch), LocalAI's
       `park_host_floor_bytes` is held to the node's ONE host floor
       (`[models] page_floor_gib`, `model_evict.rule`) — the memory that must
       stay available once weights are parked there. LocalAI reads it before
       each park and stops the model instead where it would not hold. Never
       set by hand; nothing written where no model parks, so a server without
       the patch is never asked.
    2. THE HOST. LocalAI never stops a PARKED model by itself, and the floor
       is checked only when a model is parked: the host's own claim on that
       memory is the eviction's to answer (`model_evict.host_claims` — space
       claimed, as every unload is; the budget still unloads nothing)."""
    from app.engines import localai_reclaimer, model_evict, model_load
    from app.store import platform_config
    out: dict[str, list] = {"floor": [], "stopped": []}
    try:
        platform_config.load()
        floor = int(model_evict.rule()[1])
    except Exception:   # noqa: BLE001 — the floor is not known: nothing is set by a guess
        return out
    servers = sorted(set(servers))
    for s in servers:
        try:
            if not model_load.parks(s) or floor <= 0:
                continue
            with _lock:
                seen = _park_floor_seen.get(s)
            if seen == floor:
                _park_floor_failed.discard((s, floor))
                continue
            if _settings_held(s):
                continue
            try:
                localai_reclaimer.set_park_floor(s, floor)
            except localai_reclaimer.NotAnswered as e:
                _hold_settings(s, "LocalAI's park floor", e)
                continue
            except localai_reclaimer.NotTaken as e:
                if (s, floor) not in _park_floor_failed:
                    _park_floor_failed.add((s, floor))
                    _say("warn", f"resident: LocalAI's park floor at {s} should be {floor // MIB:,} MiB — the "
                                 f"host memory that stays available once a model's weights are parked there "
                                 f"— but {e}; until it is set nothing is parked (a model gives its room back "
                                 f"by being stopped, as before); asked again at each beat")
                continue
            with _lock:
                _park_floor_seen[s] = floor
            _park_floor_failed.discard((s, floor))
            out["floor"].append(s)
            _say("info", f"resident: LocalAI's park floor set to {floor // MIB:,} MiB at {s}"
                         + (f" (it was {seen // MIB:,})" if seen else "")
                         + f" — LocalAI lists {', '.join(sorted(model_load.parks(s)))} as able to park: a "
                           f"model gives its room back by moving its weights to host memory while the host "
                           f"keeps that much available, and is stopped where it would not ([models] "
                           f"page_floor_gib) — a collection's encoder only once its run is admitted to park")
        except Exception as e:   # noqa: BLE001 — never the keeper's beat
            _say("warn", f"resident: LocalAI's park floor at {s} was not set ({type(e).__name__})")
    try:
        out["stopped"] = model_evict.host_claims(servers)
    except Exception:   # noqa: BLE001
        pass
    return out


#: server -> LocalAI's `memory_reclaimer_enabled` as its last settings answer
#: gave it (None: unread, or not a boolean)
_reclaimer_seen: dict[str, bool | None] = {}
#: (server, wanted) for which the write failed and was said: said once
_reclaimer_failed: set[tuple[str, bool]] = set()


def _reclaimer_follows(servers: Iterable[str]) -> list[str]:
    """LOCALAI'S MEMORY RECLAIMER HELD TO THE RULE IN FORCE (operator,
    2026-11-25: "A for paging"; app/engines/localai_reclaimer.py): off where idle
    models are paged — `[models] make_room = "page"`, and query mode whatever
    the file says — on otherwise. Acted on from the beat's own settings
    reading (`_threshold`): nothing is read for it while nothing is to
    change. A file that does not load changes nothing. Returns the servers
    it changed. Never raises."""
    from app.engines import localai_reclaimer, model_evict
    from app.store import platform_config
    try:
        platform_config.load()
        rule = model_evict.rule()[0]
    except Exception:   # noqa: BLE001 — the rule is not known: nothing is set by a guess
        return []
    want = localai_reclaimer.wanted(rule)
    why = ("the driver pages idle models to host memory here (query mode, or [models] make_room = \"page\"), "
           "and a card that holds more than its size reads full at every tick" if not want else
           "the rule in force unloads for room again, and the reclaimer is its net")
    changed = []
    for s in sorted(set(servers)):
        with _lock:
            seen = _reclaimer_seen.get(s)
        if seen is None or seen is want:
            _reclaimer_failed.discard((s, want))
            continue
        if _settings_held(s):
            continue
        try:
            localai_reclaimer.set_enabled(s, want)
        except localai_reclaimer.NotAnswered as e:
            _hold_settings(s, "LocalAI's memory reclaimer", e)
            continue
        except localai_reclaimer.NotTaken as e:
            if (s, want) not in _reclaimer_failed:
                _reclaimer_failed.add((s, want))
                _say("warn", f"resident: LocalAI's memory reclaimer at {s} is {'ON' if seen else 'off'} and "
                             f"should be {'ON' if want else 'OFF'} — {why} — but {e}; asked again at each beat")
            continue
        except Exception as e:   # noqa: BLE001 — never the keeper's beat
            _say("warn", f"resident: LocalAI's memory reclaimer at {s} was not set ({type(e).__name__})")
            continue
        with _lock:
            _reclaimer_seen[s] = want
        _reclaimer_failed.discard((s, want))
        changed.append(s)
        _say("info", f"resident: LocalAI's memory reclaimer turned {'ON' if want else 'OFF'} at {s} — {why}")
    return changed


def room(r: Resident) -> Room | None:
    """What loading `r` would take against what the card leaves under the
    reclaimer's line; None when it cannot be told — the model never seen
    loaded (its first load is allowed) or the card unread — and the load is
    then made, as before."""
    from app.engines import model_load
    size = model_load.size_vram(r.server, r.model)
    if size is None or _elsewhere(r):
        return None                     # on another card: nothing of this one to check
    card = _card()
    if card is None:
        return None
    total, used = card
    t = _threshold(r.server)
    return Room(size, int(t * total) - used, t)


# ---- the budget -------------------------------------------------------------------

@dataclass
class Memory:
    """What the budget keeps across restarts (`state/resident-budget.json`):
    the margin's peaks, the models' largest and at-rest sizes, the card's
    total, the eviction penalty."""
    #: bucket start (epoch s, a multiple of MARGIN_BUCKET_S) -> the largest margin sampled in it
    peaks: dict[int, int] = field(default_factory=dict)
    #: (server, model) -> the largest `size_vram` seen; 0: seen loaded, holding no VRAM
    sizes: dict[tuple[str, str], int] = field(default_factory=dict)
    #: the card's total bytes, as the probe last read it
    total: int | None = None
    #: (server, model) -> the fewest bytes of `size_vram` seen: the model at rest
    rest: dict[tuple[str, str], int] = field(default_factory=dict)
    #: the eviction penalty's bytes at `penalty_at` (epoch s, the last eviction)
    penalty: int = 0
    penalty_at: float | None = None
    #: (server, model) last seen with its backend on ANOTHER card than this
    #: one (the iGPU): it costs this card nothing (docs/notes/stt-on-igpu.md)
    elsewhere: set[tuple[str, str]] = field(default_factory=set)

    def margin(self, now: float) -> tuple[int, bool]:
        """(the working margin, whether it was measured): the peak of the
        samples in the last MARGIN_WINDOW_S, else DEFAULT_MARGIN."""
        recent = [v for t, v in self.peaks.items() if t + room_timings.get("keeper_margin_bucket_s") > now - room_timings.get("keeper_margin_window_s")]
        return (max(recent), True) if recent else (DEFAULT_MARGIN, False)

    def penalty_now(self, now: float) -> int:
        """The eviction penalty, halved once per PENALTY_HALVING_S since the
        last eviction."""
        if not self.penalty or self.penalty_at is None:
            return 0
        halvings = int(max(0.0, now - self.penalty_at) // room_timings.get("keeper_penalty_halving_s"))
        return self.penalty >> halvings if halvings < 63 else 0

    def as_json(self) -> dict[str, Any]:
        return {"margin_basis": MARGIN_BASIS, "rest_basis": REST_BASIS,
                "margin_peaks": {str(t): v for t, v in sorted(self.peaks.items())},
                "sizes": {f"{s}|{m}": v for (s, m), v in sorted(self.sizes.items())},
                "rest": {f"{s}|{m}": v for (s, m), v in sorted(self.rest.items())},
                "total": self.total, "penalty": self.penalty, "penalty_at": self.penalty_at,
                "elsewhere": sorted(f"{s}|{m}" for s, m in self.elsewhere)}

    def copy(self) -> "Memory":
        return Memory(dict(self.peaks), dict(self.sizes), self.total, dict(self.rest), self.penalty,
                      self.penalty_at, set(self.elsewhere))


def memory_path() -> Path:
    from app.store import config
    return config.louise_root() / "state" / "resident-budget.json"


def read_memory(path: Path | None = None) -> Memory:
    """The file as the last beat wrote it; a missing or broken one is empty
    (nothing measured: the defaults), never an error."""
    try:
        raw = json.loads((path or memory_path()).read_bytes())
    except (OSError, ValueError):
        return Memory()
    out = Memory()
    if not isinstance(raw, dict):
        return out

    def count(v: Any) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None
    # peaks sampled against another count of the models (before REST_FLOOR:
    # partial readings taken as at rest) measured that error, not growth
    for k, v in (raw.get("margin_peaks") or {}).items() if raw.get("margin_basis") == MARGIN_BASIS else ():
        if str(k).isdigit() and count(v) is not None:
            out.peaks[int(k)] = v
    # at-rest sizes kept under another rule (the fewest reading) are not
    # read: a paged reading among them would stay for ever (REST_BASIS)
    for name, into in (("sizes", out.sizes),
                       *((("rest", out.rest),) if raw.get("rest_basis") == REST_BASIS else ())):
        for k, v in (raw.get(name) or {}).items():
            server, sep, model = str(k).partition("|")
            if sep and model and count(v) is not None:
                into[(server, model)] = v
    for k in raw.get("elsewhere") or () if isinstance(raw.get("elsewhere"), list) else ():
        server, sep, model = str(k).partition("|")
        if sep and model:
            out.elsewhere.add((server, model))
    out.total = count(raw.get("total")) or None
    at = raw.get("penalty_at")
    if count(raw.get("penalty")) and isinstance(at, (int, float)) and not isinstance(at, bool):
        out.penalty, out.penalty_at = raw["penalty"], float(at)
    return out


def _write_memory(m: Memory) -> None:
    """Written whole and renamed; a failure is said once, and the budget
    goes on from what this process holds."""
    global _write_failed
    p = memory_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(".resident-budget.json.tmp")
        tmp.write_text(json.dumps(m.as_json(), sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)
    except OSError as e:
        with _lock:
            tell, _write_failed = not _write_failed, True
        if tell:
            _say("warn", f"resident: the budget's memory is not written ({p}: {type(e).__name__}: "
                         f"{str(e)[:200]}); a restart starts its margin from the default")


def _memory_now() -> Memory:
    """This process's memory, read from the file the first time."""
    global _memory
    with _lock:
        if _memory is not None:
            return _memory
    got = read_memory()
    with _lock:
        if _memory is None:
            _memory = got
        return _memory


def tier_of(r: Resident) -> tuple[int, int]:
    """(tier, place within it) of the model's first role in the order."""
    return min((TIER_OF.get(role, (3, 9)) for role in r.roles), default=(3, 9))


def _tier_says(tier: int) -> str:
    return f"tier {tier} of {len(TIERS)}: {TIERS.get(tier, '?')}"


def _size(r: Resident, mem: Memory) -> int | None:
    """The bytes the model holds on the card at most, as far as anyone saw:
    this process's `/system` readings and the file's; 0 for one seen loaded
    holding none; None never seen."""
    from app.engines import model_load
    if r.key in mem.elsewhere:
        return 0                        # its bytes are on another card
    got = [v for v in (mem.sizes.get(r.key), model_load.size_vram(r.server, r.model)) if v is not None]
    if got:
        return max(got)
    return 0 if model_load.seen_loaded(r.server, r.model) else None


#: an on-demand model whose largest reading is within this share of its rest
#: was never seen working (its context adds ~45 % to qwen3-4b's 2,381 MiB)
ON_DEMAND_RUNNING_GROWTH = 0.05


def _rest_size(r: Resident, mem: Memory) -> int | None:
    """The bytes the model holds AT REST — the fewest any reading gave, as
    its load left it, before a request grew its buffers; one seen only at
    its largest (a file before at-rest sizes were kept) at that; 0 on the
    CPU; None never seen. What the budget counts."""
    from app.engines import model_load
    largest = _size(r, mem)
    if r.key in mem.elsewhere:
        return 0
    if model_load.context_on_demand(r.server, r.model):
        # A model loaded with `context_on_demand` holds its weights and makes
        # its context per request (docs/notes/idle-context-brief.md §1.3). IT
        # COUNTS AT ITS WEIGHTS (operator, 2026-11-24, the two budgets above):
        # its context is the shared context budget's, kept free beside the
        # weights budget (`shared_context`), so the memory its next request
        # takes is spoken for there and never handed to another preload.
        # Until 2026-11-24 it counted at its running size (the review of
        # 2026-11-12): the three on the node were counted 5,554 MiB above what
        # they held, and that many MiB of weights stayed off the card.
        # ITS WEIGHTS ARE WHAT ITS PROCESS HELD AT REST (`_note_rested`), the
        # file's where this process has not seen it at rest. Never the fewest
        # reading of all (until 2026-11-24): a reading taken while a model
        # loads is under its weights and over the floor, and it stayed for
        # ever (the node: nemotron 2,229 MiB counted, 2,513 at rest).
        weights = _weights(r.server, r.model, mem, largest)
        return weights if weights else largest
    # A MODEL THAT KEEPS ITS CONTEXT RESTS AT WHAT ITS LOAD LEFT (2026-11-25):
    # the first steady reading of a load this process saw begin
    # (`model_load.rest_of_load`), else what the file remembers of an earlier
    # one. NEVER THE FEWEST READING (the rule until then): in query mode the
    # card held 45 GiB of models on 32, xe kept 13.3 GiB of them in host
    # memory, and the 35B — 21,449 MiB loaded — was read at 13,275 while a
    # slice of it was out: 0.62 of its largest, over REST_FLOOR, so "at rest",
    # and kept for ever. The budget then held 8 GiB the card did not have and
    # the keeper preloaded into them, which put more of the 35B out. A reading
    # smaller than the load left is the model partly off the card, whatever
    # share of it is left; the 11-09 floor told the two apart only while a
    # partial reading was under 0.38 of the whole.
    for v in (model_load.rest_of_load(r.server, r.model), mem.rest.get(r.key)):
        if _whole(v, largest):
            return v
    return largest


def _whole(rest: int | None, largest: int | None, floor: float = REST_FLOOR) -> bool:
    """A reading the model gave WHOLE on the card: at least `floor` (REST_FLOOR;
    ON_DEMAND_REST_FLOOR for a model that idles at its weights) of the most
    it was seen holding (none known: taken as it is)."""
    return bool(rest) and (not largest or rest >= floor * largest)


#: AN ON-DEMAND MODEL IS AT REST when its backend process has held the same
#: bytes for this long (`model_load.steady_vram`) AND nobody on the node has
#: asked it anything for this long (`encoder_use`, written by the embeddings
#: client of every process). The bytes alone do not say it: a stream that
#: works without pause keeps its context from one request to the next
#: (app/rage/keep.py), and the model then holds its weights AND its context,
#: steadily. 10 s is past every keep (2 s at most), past the 5 s between two
#: writes of a model's last use, and past the parts of a load (the node,
#: 2026-11-24: weights in 0.2–0.8 s, the warm-up run in 1.5–3.5 s). A model
#: whose requests leave no such record is judged on its bytes alone, and is
#: counted with its context while it works: the cautious side.
AT_REST_S = 10.0
#: (server, model) -> what its process held the LATEST time this process saw
#: it at rest (`_note_rested`). The latest, not the fewest: a wrong figure (a
#: model partly off the card; a context a request without a keep left held)
#: lasts until the next time it rests, never for ever. Read and written one
#: key at a time, WITHOUT `_lock`: `_rest_size` reads it under that lock.
_rested: dict[tuple[str, str], int] = {}


def _note_rested(keys: Iterable[tuple[str, str]], used: Mapping[tuple[str, str], float],
                 now: float) -> None:
    """Note what each of these models holds if it is at rest now (`AT_REST_S`):
    `used` the node's last request to each (epoch seconds), `now` the wall's."""
    from app.engines import model_load
    for key in keys:
        got = model_load.steady_vram(*key)
        if got is None or got[1] < room_timings.get("at_rest_s"):
            continue
        last = used.get(key)
        if last is not None and now - last < room_timings.get("at_rest_s"):
            continue                       # asked a moment ago: its context may be live
        _rested[key] = got[0]


def _weights(server: str, model: str, mem: Memory, largest: int | None) -> int | None:
    """An on-demand model's weights on the card: what its backend process held
    the latest time this process saw it at rest (`_rested`), else what the
    file remembers; None when neither is a reading of the model whole."""
    for v in (_rested.get((server, model)), mem.rest.get((server, model))):
        if _whole(v, largest, ON_DEMAND_REST_FLOOR):
            return v
    return None


def rest_known(server: str, model: str, mem: "Memory") -> int | None:
    """What `model` holds on the card AT REST, where this node knows it: an
    on-demand model's weights (`_weights`), a context-keeping one's size as
    its load left it or as the file remembers it — each only where it is a
    reading of the model whole (`_whole`). None: not known. What the
    eviction judges "in host memory" against (`model_evict.host_leftovers`);
    never the largest, which holds every working context."""
    from app.engines import model_load
    key = (server, model)
    largest = max([v for v in (mem.sizes.get(key), model_load.size_vram(server, model)) if v] or [0]) or None
    if _rest_floor(server, model) != REST_FLOOR:
        return _weights(server, model, mem, largest)
    return next((v for v in (model_load.rest_of_load(server, model), mem.rest.get(key)) if _whole(v, largest)),
                None)


def _rest_floor(server: str, model: str) -> float:
    from app.engines import model_load
    return ON_DEMAND_REST_FLOOR if model_load.context_on_demand(server, model) else REST_FLOOR


def _context_size(r: Resident, mem: Memory) -> int | None:
    """The context an on-demand model makes per request and gives back: the
    most it was seen holding less its weights. None for a model that keeps
    its context (it is in its own sizes), one on another card, and one never
    seen with its context — LocalAI's `size_vram` shows an on-demand model's
    weights alone (the node, 2026-11-23: bge-m3 651 MB idle and working), so
    only a reading from before the option, kept in the file, tells it."""
    from app.engines import model_load
    if r.key in mem.elsewhere or not model_load.context_on_demand(r.server, r.model):
        return None
    largest, weights = _size(r, mem), _rest_size(r, mem)
    if not largest or not weights or largest <= weights * (1 + ON_DEMAND_RUNNING_GROWTH):
        return None
    return largest - weights


def shared_context(want: Iterable[Resident], mem: Memory,
                   floor: int = CONTEXT_RESERVE) -> tuple[int, tuple[tuple[str, int], ...]]:
    """THE SHARED CONTEXT BUDGET for the set, and the contexts it is made of:
    the CONTEXTS_AT_ONCE largest known contexts of its on-demand models,
    never less than `floor` (CONTEXT_RESERVE: a context never seen is held by
    it — the largest seen so far is 2,948 MiB)."""
    known = sorted(((c, r.model) for r in want if (c := _context_size(r, mem))), reverse=True)[:CONTEXTS_AT_ONCE]
    return max(int(floor), sum(c for c, _ in known)), tuple((m, c) for c, m in known)


def _last_used() -> dict[tuple[str, str], float]:
    """When each (server, model) last answered a request on this node
    (node_state `encoder_use`), read without creating or writing anything."""
    from app.store import node_state
    try:
        return node_state.peek(node_state.encoder_last_used, {}, error={}, table="encoder_use")
    except Exception:   # noqa: BLE001 — unread: no recency, the sizes order the tiers
        return {}


@dataclass(frozen=True)
class Placed:
    """One model of the set, in the budget's order."""
    resident: Resident
    rank: int                    # 1: the first placed
    tier: int
    size: int | None             # bytes at rest (0: no VRAM); None: never seen
    largest: int | None          # the most bytes seen (what the room check reads)
    counted: int                 # what the budget counts it at
    last_used: float | None      # epoch seconds of its last request on this node; None: none kept
    fits: bool
    why: str                     # in words, the budget included
    detail: str = ""             # out of the budget: why, the budget left out (the event log's line)
    #: preloaded OVER the card, to be paged (`OVER_THE_CARD_IN_QUERY_MODE`): out of
    #: the budget, its bytes taken from nobody, its load made only by paging
    over: bool = False


@dataclass(frozen=True)
class Plan:
    """The set in priority order against the budget; `line` None: the card
    was never read, and the budget decides nothing."""
    placed: tuple[Placed, ...]
    line: int | None
    threshold: float
    margin: int
    measured: bool
    median: int | None
    penalty: int = 0
    #: the shared context budget (`shared_context`), and the contexts it is made of
    reserve: int = 0
    contexts: tuple[tuple[str, int], ...] = ()

    @property
    def kept(self) -> int:
        """What is kept under the line beside the weights: the growth measured
        (the margin: what the models that keep their buffers grew by, and
        anything else on the card) AND the shared context budget."""
        return self.margin + self.reserve

    @property
    def budget(self) -> int | None:
        return None if self.line is None else self.line - self.kept - self.penalty

    @property
    def fitting(self) -> frozenset[tuple[str, str]]:
        return frozenset(p.resident.key for p in self.placed if p.fits)

    def says(self) -> str:
        if self.line is None:
            return "no budget: the card was never read, so every model of the set is preloaded as before"
        how = (f"measured over {room_timings.get('keeper_margin_window_s') / 3600:.0f} h" if self.measured else
               "the default: nothing measured in the last "
               f"{room_timings.get('keeper_margin_window_s') / 3600:.0f} h")
        pen = f" − {self.penalty // MIB:,} MiB for evictions" if self.penalty else ""
        return (f"the budget is {max(0, self.budget) // MIB:,} MiB for weights (the {self.threshold:.2f} "
                f"line {self.line // MIB:,} MiB − growth {self.margin // MIB:,} MiB, {how} − the shared "
                f"context budget {self.reserve // MIB:,} MiB, {self.context_says()}{pen})")

    def context_says(self) -> str:
        """What the shared context budget is made of, in words."""
        made = sum(c for _, c in self.contexts)
        if self.contexts and made >= self.reserve:
            return " + ".join(f"{m} {c // MIB:,}" for m, c in self.contexts)
        return ("its floor" + (f" (the contexts known, {made // MIB:,} MiB, are under it)" if self.contexts
                               else ": no on-demand context is known"))


def _ago(seconds: float) -> str:
    if seconds < 3600:
        return f"{max(0, seconds) / 60:.0f} min"
    if seconds < 2 * 86400:
        return f"{seconds / 3600:.0f} h"
    return f"{seconds / 86400:.0f} days"


def plan(want: Iterable[Resident], mem: Memory, *, threshold: float,
         used: dict[tuple[str, str], float], now: float, reserved: int = 0,
         reserve: int | None = None, over: frozenset[str] = frozenset()) -> Plan:
    """THE BUDGET, filled: the set in priority order (`tier_of`; within a
    tier the most recently used first, then the never used, smaller first),
    each at its AT-REST size (never seen: the median of the set's known
    sizes, else nothing), placed first-fit under threshold × total − the
    margin − the eviction penalty. `over`: the roles a model the budget does
    not hold is preloaded for all the same, over the card, to be paged
    (`OVER_THE_CARD_IN_QUERY_MODE`; never the chat model). Pure: the caller
    reads the card, the threshold, the use and the mode."""
    want = list(want)
    sizes = {r.key: _rest_size(r, mem) for r in want}
    known = sorted(v for v in sizes.values() if v)
    median = int(statistics.median(known)) if known else None
    counted = {k: (v if v is not None else (median or 0)) for k, v in sizes.items()}

    def order(r: Resident):
        tier, place = tier_of(r)
        t = used.get(r.key)
        return (tier, place, 0 if t is not None else 1, -t if t is not None else counted[r.key], r.model,
                r.server)
    ranked = sorted(want, key=order)
    margin, measured = mem.margin(now)
    penalty = mem.penalty_now(now) + int(reserved)
    keep, contexts = shared_context(want, mem, CONTEXT_RESERVE if reserve is None else int(reserve))
    line = None if not mem.total else int(threshold * mem.total)
    budget = None if line is None else line - margin - keep - penalty
    uses: dict[int, list[float]] = {}
    for r in ranked:
        if used.get(r.key) is not None:
            uses.setdefault(tier_of(r)[0], []).append(used[r.key])
    taken, placed = 0, []
    head = Plan((), line, threshold, margin, measured, median, penalty, keep, contexts)
    for rank, r in enumerate(ranked, 1):
        tier, size, need, t = tier_of(r)[0], sizes[r.key], counted[r.key], used.get(r.key)
        seen = ("on another card: costs this one nothing" if r.key in mem.elsewhere else
                "never seen: counted at the set's median" if size is None and median else
                "never seen, nor any model of the set: counted at nothing until a load is seen"
                if size is None else "holds no VRAM" if size == 0 else "")
        detail = ""
        if budget is None:
            fits, why = True, "no budget: the card was never read"
        elif need == 0:
            fits, why = True, f"in the budget: costs the card nothing ({seen})"
        elif taken + need <= budget:
            taken += need
            fits, why = True, (f"in the budget: {taken // MIB:,} of {max(0, budget) // MIB:,} MiB taken "
                               f"with it" + (f" ({seen})" if seen else ""))
        else:
            tier_uses = uses.get(tier, [])
            when = ("never used here" if t is None else f"last used {_ago(now - t)} ago"
                    + (", the least recently used of its tier" if len(tier_uses) > 1 and t == min(tier_uses)
                       else ""))
            detail = (f"rank {rank} of {len(ranked)}, {_tier_says(tier)}, {when}; the models placed above "
                      f"it take {taken // MIB:,} MiB and it needs {need // MIB:,} MiB"
                      + (f" ({seen})" if seen else "")
                      + " — loaded at its first request, then left to the reclaimer's LRU")
            if "chat" in r.roles:
                # THE CHAT MODEL'S ROOM IS HANDED TO NOBODY (2026-11-25). Every
                # answer loads it, and a mode's switch loads it, whether the
                # budget holds it or not; left out of the budget with its
                # bytes uncounted, the budget filled with the models below it
                # — on the card BESIDE it (the node in query mode, 15:58:24Z:
                # the 35B "not preloaded" at 21,416 MiB of a 19,545 MiB budget,
                # then MADLAD and four more "in the budget"). It is still not
                # preloaded; its bytes are taken, and what is left for the
                # rest may be nothing.
                taken += need
                detail += "; its room is kept for it — nothing below it is preloaded into it"
            elif over.intersection(r.roles):
                # OVER THE CARD, TO BE PAGED (the constant's comment): in the
                # set, its bytes taken from nobody below it
                placed.append(Placed(r, rank, tier, size, _size(r, mem), need, t, True, (
                    f"preloaded over the card, to be paged — {head.says()}; rank {rank} of {len(ranked)}, "
                    f"{_tier_says(tier)}; the models placed above it take {taken // MIB:,} MiB and it needs "
                    f"{need // MIB:,} MiB" + (f" ({seen})" if seen else "")
                    + " — query mode pages instead of unloading: loaded only where the driver can page for "
                      "it, and its idle memory paged to the host when the card needs the room (operator, "
                      "2026-12-08)"), over=True))
                continue
            fits, why = False, f"not preloaded — {head.says()}; {detail}"
        placed.append(Placed(r, rank, tier, size, _size(r, mem), need, t, fits, why, detail))
    return Plan(tuple(placed), line, threshold, margin, measured, median, penalty, keep, contexts)


def _plan_now(want: Iterable[Resident], mem: Memory | None = None) -> Plan:
    """`plan` over what the node knows now: its memory, LocalAI's line (the
    strictest of the set's servers), the use rows — less what a running gate
    holds for its twin (`reserve`)."""
    want = list(want)
    mem = mem or _memory_now()
    with _lock:
        mem = mem.copy()
        # THE TWIN'S ROOM, held from the budget: what its gate unloaded is not
        # loaded back under it while the gate runs (app/engines/gate_twin.py `make_room`)
        held = sum(_reserved.values())
    t = min((_threshold(s) for s in sorted({r.server for r in want})), default=DEFAULT_THRESHOLD) \
        if mem.total else DEFAULT_THRESHOLD
    return plan(want, mem, threshold=t, used=_last_used(), now=_wall(), reserved=held, over=_over_roles())


def _over_roles() -> frozenset[str]:
    """The roles preloaded over the card now: `OVER_THE_CARD_IN_QUERY_MODE`
    in query mode, none otherwise (an unread mode: none, the budget's word)."""
    from app.engines import model_evict
    try:
        return OVER_THE_CARD_IN_QUERY_MODE if model_evict.query_mode() else frozenset()
    except Exception:   # noqa: BLE001
        return frozenset()


# ---- room held for a gate's twin (app/engines/gate_twin.py) ---------------------------------

#: (server, twin) -> bytes a running gate holds on the card for its twin
_reserved: dict[tuple[str, str], int] = {}


def reserve(key: tuple[str, str], size: int) -> None:
    with _lock:
        _reserved[key] = int(size)


def unreserve(key: tuple[str, str]) -> None:
    with _lock:
        _reserved.pop(key, None)


def _held_now(servers: Iterable[str], mem: Memory,
              rested: Callable[[], None] | None = None) -> dict[tuple, int] | None:
    """Every model the set's runners hold, {(model, pid) or (server, model):
    (its bytes AT REST, its bytes in this reading, the context it makes on
    demand — 0 for one that keeps its own, or whose context was never seen)}
    — at rest: the fewest of this reading and what is known of it at rest —
    read fresh; None when one cannot say or gives no sizes. `rested` is called
    between the reading and the count: the models at rest in THIS reading
    are counted at what it shows (`_note_rested`)."""
    from app.engines import model_load
    out: dict[tuple, tuple[int, int, int]] = {}
    read = {s: model_load.held_sizes(s, max_age_s=0.0) for s in sorted(set(servers))}
    if rested is not None and all(got is not None for got in read.values()):
        rested()
    for s, got in read.items():
        if got is None:
            return None
        for m, (pid, size) in got.items():
            k = (m, pid) if pid is not None else (s, m)
            if m in model_load.parked(s):
                # PARKED: its weights are in host memory and this reading is
                # what its process still holds here — counted as read, never
                # "whole": what a return commits is a load, placed as one
                was = out.get(k, (0, 0, 0))
                out[k] = (max(int(size or 0), was[0]), max(int(size or 0), was[1]), was[2])
                continue
            largest = max([size] + [v for v in (mem.sizes.get((s, m)), model_load.size_vram(s, m)) if v])
            # an on-demand model at its weights, as `_rest_size` counts it: its
            # context is the shared budget's, taken out of the sample by the
            # caller (`_remember`), never counted in the model and in the margin
            floor = _rest_floor(s, m)
            known = ((_weights(s, m, mem, largest),) if floor != REST_FLOOR
                     else (model_load.rest_of_load(s, m), mem.rest.get((s, m))))
            whole = [v for v in (size, *known) if _whole(v, largest, floor)]
            # a model partly off the card counts whole: what it will hold again once used
            rest = (min(whole) if whole else largest) if size else 0
            context = (_context_size(Resident(s, m, (), ()), mem) or 0) if size else 0
            was = out.get(k, (0, 0, 0))
            out[k] = (max(rest, was[0]), max(int(size or 0), was[1]), max(context, was[2]))
    return out


#: what `_overcommitted` last said, so it is said once per change
_over_said: tuple[int, int, tuple[str, ...]] | None = None
#: A MODEL NEVER KNOWN AT REST is learnt from a reading only while the card
#: has clear room — its count at most this share of its total: a slice of a
#: large idle model can be in host memory with no model reading short (the
#: 35B at 0.62 of itself), and the card is then full to the brim (99 % on the
#: node). At rest the node's card stands at 87 %, so the reading comes on a
#: calm beat; until then the model counts at its largest
LEARN_ROOM = 0.9


def _overcommitted(servers: Iterable[str], mem: Memory, card: tuple[int, int],
                   there: frozenset[int] = frozenset()) -> tuple[int, int, tuple[str, ...]] | None:
    """Whether the driver holds part of this card's models in HOST memory
    now: (the bytes the models LocalAI holds here take at rest, the card's
    total bytes, the models read short) — or None: they are on the card
    whole, or it cannot be told. Two signs, either one enough:

      - a model READS SHORT: under its own floor of the most it was seen
        holding (`_rest_floor`: the node in query mode, 2026-11-25 —
        tts-omnivoice 1.1 MiB, dar-legal-it 0.5, nemotron 0.4, bge-m3 0.4 on
        the card, 13.3 GiB of the models in the driver's gtt);
      - what the models take AT REST — each at what is known of it, one not
        known at this reading — is more than the card's total: they cannot
        all be on it.

    NOT the sum of their largest sizes: those include every working context,
    and thirteen models at their largest are over the card on a node where
    all thirteen rest on it with room to spare (28.4 of 32.7 GiB). Past its
    total the driver MUST put something elsewhere — xe moves the buffers used
    least recently — and then NO READING SAYS WHAT A MODEL HOLDS AT REST: its
    `size_vram` is what is left of it, and the card's count stops at its
    total. So nothing is learnt from such a reading: no at-rest size, no
    margin sample (`_remember`)."""
    from app.engines import model_load
    try:
        whole, short = 0, []
        for s in sorted(set(servers)):
            got = model_load.held_sizes(s)
            if got is None:
                return None
            for m, (pid, size) in sorted(got.items()):
                if not size or (s, m) in mem.elsewhere or pid in there:
                    continue
                if m in model_load.parked(s):
                    whole += int(size)              # parked: it reads short because it was moved, on purpose
                    continue
                largest = max([int(size)] + [v for v in (mem.sizes.get((s, m)), model_load.size_vram(s, m)) if v])
                floor = _rest_floor(s, m)
                known = (_weights(s, m, mem, largest) if floor != REST_FLOOR else
                         next((v for v in (model_load.rest_of_load(s, m), mem.rest.get((s, m)))
                               if _whole(v, largest)), None))
                if size < floor * largest:
                    short.append(m)
                    whole += known or largest       # certainly more than what is left of it
                else:
                    whole += known or int(size)
    except Exception:   # noqa: BLE001 — cannot be told: taken as fitting, as before
        return None
    if short or (card[0] and whole > card[0]):
        return whole, int(card[0]), tuple(short)
    return None


def _say_overcommitted(over: tuple[int, int, tuple[str, ...]] | None) -> None:
    global _over_said
    with _lock:
        before, _over_said = _over_said, over
    if over is not None and before is None:
        short = over[2]
        # WHERE THE RULE IN FORCE PAGES (query mode, operator 2026-11-25; or
        # `make_room = "page"`) this is the card as it is meant to be: said,
        # not warned of. Anywhere else nobody chose it
        try:
            from app.engines import model_evict
            expected = model_evict.rule()[0] == "page"
        except Exception:   # noqa: BLE001 — the rule unread: a warning, as before
            expected = False
        _say("info" if expected else "warn", f"resident: THE CARD IS OVER-COMMITTED — "
                     + (f"{len(short)} model(s) read short on the card ({', '.join(short[:6])}"
                        f"{' …' if len(short) > 6 else ''}), and " if short else "")
                     + f"the models LocalAI holds take {over[0] // MIB:,} MiB at rest against the card's "
                       f"{over[1] // MIB:,} MiB: the driver keeps the difference in host memory and brings a "
                       f"model back when it is used"
                       + (" — the rule in force here (the driver pages; nothing is unloaded while the host "
                          "has memory)" if expected else "")
                       + ". No at-rest size and no margin is learnt from readings taken now; the budget "
                         "stands on what was learnt before")
    elif over is None and before is not None:
        _say("info", f"resident: the card holds its models whole again (they took {before[0] // MIB:,} MiB "
                     f"at rest against the card's {before[1] // MIB:,} MiB)")


def _settling(now: float | None = None) -> bool:
    """Whether the node RESUMED less than SETTLE_S ago: its last mode write
    turned a mode that preloads nothing into one that does (node_state's
    history; its clock is the wall's)."""
    from app.store import node_state
    hist = node_state.mode_history()
    if len(hist) < 2:
        return False
    last, prev = hist[-1], hist[-2]
    at = float(last.get("at") or 0)
    now = time.time() if now is None else now
    return (last.get("state") in PRELOADING_MODES and prev.get("state") not in PRELOADING_MODES
            and 0 <= now - at < room_timings.get("keeper_settle_s"))


def _remember(want: list[Resident]) -> Memory:
    """The beat's part of the budget: the set's sizes as this process saw
    them merged into the memory (the largest and the fewest kept), the
    card's total, one sample of the margin — the card's count minus the
    at-rest sizes of what LocalAI lists loaded, read before and after it —
    unless this keeper's own load runs or the node resumed less than
    SETTLE_S ago; peaks older than the window dropped; the file written when
    anything changed."""
    from app.engines import model_load
    mem = _memory_now()
    servers = {r.server for r in want}
    with _lock:
        loading = _warm_thread is not None and _warm_thread.is_alive()
    settling = _settling()
    card = sample = None
    fits_whole = False                  # whether a reading taken now says what a model holds at rest
    moved: dict[tuple[str, str], bool] = {}
    if servers:
        with _lock:
            frozen = mem.copy()
        # which on-demand models are at rest in each reading: what they hold
        # then is their weights (`_weights`), noted BEFORE the reading is
        # counted, so the beat that first sees a model at rest already
        # counts it right
        used, at = _last_used(), _wall()
        on_demand = [r.key for r in want if _rest_floor(r.server, r.model) != REST_FLOOR]

        def rested() -> None:
            _note_rested(on_demand, used, at)
        before = None if loading or settling else _held_now(servers, frozen, rested)
        card = _card()
        with _lock:
            here, there = _pids_seen
        after = None if before is None or card is None else _held_now(servers, frozen, rested)
        if before is not None and after is not None and card is not None:
            held = dict(before)
            for k, v in after.items():
                was = held.get(k, (0, 0, 0))
                held[k] = (max(v[0], was[0]), max(v[1], was[1]), max(v[2], was[2]))
            # a model on another card: its bytes are not in this card's count
            mine = [v for k, v in held.items() if k[1] not in there]
            at_rest, read_now = sum(v[0] for v in mine), sum(v[1] for v in mine)
            # WHAT THE CARD HOLDS BEYOND LOCALAI'S OWN COUNT OF ITS MODELS is
            # taken for the contexts the loaded on-demand models have live at
            # this sample — as far as CONTEXTS_AT_ONCE of them can make —
            # and stays out of the growth: LocalAI counts such a model at its
            # weights, working or not (the node, 2026-11-23), and its context
            # has the shared budget apart, so counted here too a working
            # encoder's context would be kept twice. Anything past that is
            # growth, as before (a load in flight, a program outside LocalAI)
            beyond = max(0, card[1] - read_now)
            live = sum(sorted((v[2] for v in mine), reverse=True)[:CONTEXTS_AT_ONCE])
            sample = max(0, card[1] - at_rest - min(beyond, live))
        # OVER-COMMITTED: the driver holds part of the models in host memory,
        # and neither the card's count nor a model's says what rests where
        over = None if card is None else _overcommitted(servers, frozen, card, there)
        _say_overcommitted(over)
        if over is not None:
            sample = None
        fits_whole = (card is not None and over is None and not loading and not settling
                      and bool(card[0]) and card[1] <= LEARN_ROOM * card[0])
        if card is not None:
            moved = _where(servers, here, there)
    now = _wall()
    with _lock:
        before_json = json.dumps(mem.as_json(), sort_keys=True)
        for key, other in moved.items():
            if other:
                mem.elsewhere.add(key)
            else:
                mem.elsewhere.discard(key)
        for r in want:
            if r.key in mem.elsewhere:
                continue                    # its readings are another card's
            v = _size(r, mem)
            if v is not None and v > mem.sizes.get(r.key, -1):
                mem.sizes[r.key] = v
        for k in [k for k, v in mem.rest.items() if not _whole(v, mem.sizes.get(k), _rest_floor(*k))]:
            del mem.rest[k]                            # read while partly off the card: not at rest
        for r in want:
            if r.key in mem.elsewhere:
                continue
            largest = mem.sizes.get(r.key)
            floor = _rest_floor(r.server, r.model)
            if floor != REST_FLOOR:
                # an on-demand model's weights: what its process held the
                # latest time it rested, REPLACING what the file had (a restart
                # counts it at its weights at once; a wrong figure lasts until
                # the next time it rests, never for ever)
                v = _rested.get(r.key)
                if _whole(v, largest, floor) and v != mem.rest.get(r.key):
                    mem.rest[r.key] = v
                continue
            # a model that keeps its context: what its LOAD left, where this
            # process saw the load begin — REPLACING what the file had, as an
            # on-demand model's weights do; never a later, smaller reading
            # (`_rest_size`: that is the model partly in host memory)
            v = model_load.rest_of_load(r.server, r.model)
            if _whole(v, largest, floor):
                if v != mem.rest.get(r.key):
                    mem.rest[r.key] = v
            elif r.key not in mem.rest and fits_whole:
                # NEVER LEARNT, and this process did not see its load begin (it
                # started with the model loaded): what its process holds now,
                # read twice the same, while the card holds everything whole —
                # as its load left it, or grown by a request since (the
                # cautious side). Once: a later reading never lowers it
                got = model_load.steady_vram(r.server, r.model)
                if got is not None and got[1] > 0 and _whole(got[0], largest, floor):
                    mem.rest[r.key] = got[0]
        if card is not None and card[0] != mem.total:
            mem.total = card[0]
        if sample is not None:
            b = int(now // room_timings.get("keeper_margin_bucket_s") * room_timings.get("keeper_margin_bucket_s"))
            if sample > mem.peaks.get(b, -1):
                mem.peaks[b] = sample
        for b in [b for b in mem.peaks if b + room_timings.get("keeper_margin_bucket_s") <= now - room_timings.get("keeper_margin_window_s")]:
            del mem.peaks[b]
        changed = json.dumps(mem.as_json(), sort_keys=True) != before_json
        snapshot = mem.copy()
    if changed:
        _write_memory(snapshot)
    return mem


def _where(servers: Iterable[str], here: frozenset[int], there: frozenset[int]) -> dict[tuple[str, str], bool]:
    """{(server, model): on another card} for every loaded model whose
    backend pid the probe placed — on another card and not this one (True),
    or on this one (False); a model the probe did not place is left out, and
    keeps what was last seen of it."""
    from app.engines import model_load
    out: dict[tuple[str, str], bool] = {}
    for s in sorted(set(servers)):
        got = model_load.held_sizes(s) or {}
        for m, (pid, _size) in got.items():
            if pid in there:
                out[(model_load.server_of(s), m)] = True
            elif pid in here:
                out[(model_load.server_of(s), m)] = False
    return out


def _say_budget(p: Plan) -> None:
    """The event log, once per change: the models that fell out of the
    budget, each with why, and the ones back in it."""
    global _out_said
    global _over_card_said
    out = {pl.resident.key: pl for pl in p.placed if not pl.fits}
    over = {pl.resident.key: pl for pl in p.placed if pl.over}
    with _lock:
        before, over_before = _out_said, _over_card_said
        _out_said, _over_card_said = frozenset(out), frozenset(over)
    fell = [out[k] for k in out if k not in before]
    back = [pl for pl in p.placed if pl.fits and not pl.over and pl.resident.key in before]
    went_over = [over[k] for k in over if k not in over_before]
    if fell:
        _say("info", f"resident: not preloaded — {p.says()}: "
                     + "; ".join(f"{pl.resident.model} — {pl.resident.says()} — {pl.detail}" for pl in fell))
    if back:
        _say("info", f"resident: back in the budget — {p.says()}: "
                     + ", ".join(f"{pl.resident.model} (rank {pl.rank})" for pl in back))
    if went_over:
        _say("info", "resident: " + "; ".join(f"{pl.resident.model} — {pl.resident.says()} — {pl.why}"
                                              for pl in went_over))


def _penalize(r: Resident, stayed_s: float) -> None:
    """THE FEEDBACK: a model this keeper preloaded was evicted `stayed_s`
    after its load — the reclaimer saw the card past its line, whatever a
    beat's sample missed. Its at-rest size is added to the penalty at once
    (what is left of it, halved per PENALTY_HALVING_S, plus this), kept in
    the file and said."""
    mem = _memory_now()
    now = _wall()
    with _lock:
        size = _rest_size(r, mem) or 0
        if not size:
            return
        mem.penalty, mem.penalty_at = mem.penalty_now(now) + size, now
        total, snapshot = mem.penalty, mem.copy()
    _write_memory(snapshot)
    _say("info", f"resident: the budget shrank by {size // MIB:,} MiB: {r.model} was evicted "
                 f"{stayed_s / 60:.0f} min after its load ({_tier_says(tier_of(r)[0])}) — the penalty "
                 f"on the margin is {total // MIB:,} MiB, halved after each "
                 f"{room_timings.get('keeper_penalty_halving_s') / 3600:.0f} h without another such eviction")


def _due(r: Resident, now: float) -> bool:
    """Whether `r`, found off the card, may be loaded now. A model this
    keeper loaded and finds off the card again within REEVICTED_WITHIN_S was
    evicted because space was claimed: it waits BACKOFF_FIRST_S, doubled at
    each repeat up to BACKOFF_CAP_S, and that is said — and the budget
    shrinks by its at-rest size (`_penalize`); one that stayed longer
    starts the count again."""
    said = evicted = None
    with _lock:
        t = _track.setdefault(r.key, _Track())
        stayed = None if t.warmed_at is None else now - t.warmed_at
    # AN UNLOAD LOUISE MADE ITSELF IS NO EVICTION (München, 2026-11-25: a
    # question took the card ten minutes after the switch to embed mode, and
    # the keeper took the encoders it unloaded for the reclaimer's work — a
    # ten-minute back-off and 8,880 MiB off the budget for two hours). The
    # back-off and the penalty are feedback on what the RECLAIMER evicts;
    # what a question, a load's room, a change of mode or a gate unloaded is
    # in the node's record (app/engines/own_unloads.py), read outside the lock
    own = None
    if stayed is not None and stayed < room_timings.get("keeper_reevicted_within_s"):
        from app.engines import own_unloads
        own = own_unloads.since(r.key, stayed + room_timings.get("keeper_own_unload_slack_s"))
    with _lock:
        if t.warmed_at is not None:
            stayed = now - t.warmed_at
            t.warmed_at = None
            if own is not None:
                pass                               # Louise's own doing: no strike, and due as it was
            elif stayed < room_timings.get("keeper_reevicted_within_s"):
                t.strikes += 1
                wait = min(room_timings.get("keeper_backoff_first_s") * 2 ** (t.strikes - 1), room_timings.get("keeper_backoff_cap_s"))
                t.next_try = now + wait
                said = (f"resident: {r.model} — {r.says()} — off the card again {stayed / 60:.0f} min "
                        f"after its load: space is claimed, so it is not loaded again for "
                        f"{wait / 60:.0f} min (back-off {t.strikes}, at most "
                        f"{room_timings.get('keeper_backoff_cap_s') / 3600:.0f} h; {_tier_says(tier_of(r)[0])})")
                evicted = stayed
            else:
                t.strikes = 0
        due = now >= t.next_try
    if said:
        _say("info", said)
    if evicted is not None:
        _penalize(r, evicted)
    return due


def node_embeds(state: str | None = None) -> bool:
    """Whether the node embeds anything in this run mode (`node_state.runs`,
    the one resolution every gate reads: the run mode, the mode of use's
    network choice and the profile in force). Unreadable: taken as embedding,
    the set as it always was."""
    from app.store import node_state
    try:
        return bool(node_state.runs(state or node_state.worker_state(), node_state.EMBED))
    except Exception:   # noqa: BLE001
        return True


def preloads(state: str | None = None) -> tuple[bool, str]:
    """(whether the node's mode preloads the set now, why, in words).
    `state`: the node's mode as read by the caller (a command peeks it);
    None reads it. The profile's mode counts too: the stricter wins."""
    from app.store import cpu_limit, node_state
    if state is None:
        try:
            state = node_state.worker_state()
        except Exception:   # noqa: BLE001 — unreadable: preloads nothing, as every gate reads it
            state = "unknown"
    if state not in PRELOADING_MODES:
        return False, (f"the node is {state}: the GPU is the operator's (2026-10-23), so nothing is "
                       f"preloaded for Ask, and nothing unloaded")
    lim = cpu_limit.current()
    if lim.mode is not None and lim.mode not in PRELOADING_MODES:
        return False, (f"profile {lim.profile} holds the node to {lim.mode}"
                       + (f" until {lim.until:%H:%M}" if lim.until else "")
                       + ": nothing is preloaded for Ask, and nothing unloaded")
    return True, (f"the node is {state}" + (f", profile {lim.profile} ({lim.mode})" if lim.mode else "")
                  + ": the set is preloaded")


_orphans_at: float | None = None


def _question_now() -> bool:
    try:
        from app.rage import dispatch
        return dispatch.interactive_active()
    except Exception:   # noqa: BLE001 — an unreadable claim holds nothing back
        return False


def _release_orphan_pins(want: list[Resident], now: float) -> None:
    """Every ORPHAN_CHECK_S, the set's models pinned with no holder are
    unpinned (model_pins.release_orphans): preloaded, never pinned."""
    global _orphans_at
    from app.engines import model_pins
    with _lock:
        if not want or (_orphans_at is not None and now - _orphans_at < model_pins.ORPHAN_CHECK_S):
            return
        _orphans_at = now
    try:
        model_pins.release_orphans([r.key for r in want])
    except Exception as e:   # noqa: BLE001 — a beat never raises past a model
        _say("error", f"resident: the orphan pin check failed ({type(e).__name__}: {e})")


def beat(served: Iterable[Any], *, embed_mode: Callable[[Any], str], state: str | None = None,
         stop: Callable[[], bool] = lambda: False) -> dict[str, Any]:
    """One beat of the worker's keeper: the set resolved, its changes said,
    the budget measured and filled (`_remember`, `plan`), the models of it
    in the budget the runner does not list loaded — and not backing off —
    loaded behind (`_warm_all`, which checks each one's budget and room
    again, and makes the room from the models used least recently, operator
    2026-11-16). Pins nothing; unloads only for a load's room. Returns what
    it did. Never raises
    past a model."""
    global _last, _last_why, _out_said, _over_card_said
    sw = switches()
    ok, why = preloads(state)
    want = wanted(served, embed_mode=embed_mode, sw=sw, embeds=node_embeds(state),
                  searched=selected()) if ok else []
    by_key = {r.key: r for r in want}
    with _lock:
        before = dict(_last)
        said = _last_why
        _last = by_key
        for gone in [k for k in _track if k not in by_key]:
            del _track[gone]
    _say_changes(before, by_key, sw, ok, why, said)
    if want:
        with _lock:
            _last_why = None
    now = _now()
    _release_orphan_pins(want, now)
    missing = [r for r in want if r.warm is not None and _loaded(r) is False]
    on_time = {r.key for r in missing if _due(r, now)}   # an eviction shrinks the budget below
    p = None
    if want:
        p = _plan_now(want, _remember(want))
        _say_budget(p)
        _reclaimer_follows(r.server for r in want)
        _parked_follow(r.server for r in want)
        # UNDER A PAGING RULE THE HOST'S FLOOR AT EVERY BEAT, not only at a
        # load the keeper makes (2026-11-29, the global OOM: `model_evict.
        # host_pages`)
        from app.engines import model_evict
        model_evict.note_memory([r.server for r in want])
        model_evict.note_hand_use([r.server for r in want])
        model_evict.host_pages([r.server for r in want], by_key)
        with _lock:
            loading = _warm_thread is not None and _warm_thread.is_alive()
        if not _question_now() and not loading and not _settling():
            # NEVER BESIDE A LOAD OF THE KEEPER'S OWN, nor in the minutes after
            # a resume: a model on its way to the card is not one left behind.
            # LEAVING A PAGING RULE GIVES THE HOST ITS MEMORY BACK (München,
            # 2026-11-25): the idle models the driver still holds in host
            # memory are stopped — the eviction's to do (`model_evict.
            # host_leftovers`; the budget still unloads nothing) — and those
            # of this set are loaded back onto the card by the ordinary loads
            # of the next beats. Not an eviction the reclaimer made: no
            # back-off and no penalty on the budget follow from it (`_due`,
            # app/engines/own_unloads.py)
            from app.engines import model_evict
            model_evict.host_leftovers((r.server for r in want), by_key)
            # IN EMBED MODE THE CARD GOES BACK TO THE EMBEDDERS (operator, 2026-12-17): what a question
            # left over the card, where no corpus request stood aside to see it end (`question_card.
            # after_question`), at the next beat
            for s in sorted({r.server for r in want} | model_evict.ask_servers()):
                model_evict.give_back_to_embedders(s, why="the keeper's beat")
    else:
        with _lock:
            _out_said = _over_card_said = frozenset()
    fits = p.fitting if p is not None else frozenset()
    rank = {pl.resident.key: pl.rank for pl in p.placed} if p is not None else {}
    wanted_now = sorted((r for r in missing if r.key in fits), key=lambda r: rank.get(r.key, 0))
    due = [r for r in wanted_now if r.key in on_time]
    # A PERSON'S QUESTION HOLDS THE CARD (docs/notes/ask-card-workflow.md):
    # nothing is loaded behind it — the question unloads the corpus encoders
    # and, after its search, its query encoders, and loads the answer's own
    # models itself (app/ask/question_card.py); a beat that loaded them back
    # would undo it. The keeper resumes when the claim ends.
    question = _question_now()
    warming = _start_warm(due, stop) if due and not question else []
    _note_first_beat()          # after the loads have started: no gap for `holds_embedding`
    return {"set": sorted(by_key), "warming": [r.key for r in warming], "question": question,
            "backing_off": sorted(r.key for r in wanted_now if r.key not in on_time),
            "out_of_budget": sorted(k for k in by_key if k not in fits),
            "budget": None if p is None else p.budget,
            "preloads": ok, "why": why}


def _say_changes(before: dict, now: dict, sw: Switches, ok: bool, why: str,
                 said: str | None) -> None:
    """The event log: what entered the set and what left it, each model with
    its roles and collections — only what changed since the last beat."""
    global _last_why
    added = [now[k] for k in now if k not in before]
    gone = [before[k] for k in before if k not in now]
    if added:
        _say("info", f"resident (trial, operator 2026-11-08): preloading {len(added)} model(s) for Ask, "
                     f"not pinned — the reclaimer evicts the least recently used when space is "
                     f"claimed — each as the budget allows: " + "; ".join(f"{r.model} — {r.says()}"
                                                                          for r in added))
    if gone:
        if not ok:
            reason = why
        else:
            off = [s for s, on in ((ASK, sw.ask), (SPEECH, sw.speech)) if not on]
            reason = (f"[models] {' and '.join(f'{s} = false' for s in off)}, or no served collection "
                      f"uses them any more (removed, paused, or its embed set to off)" if off else
                      "no served collection uses them any more (removed, paused, or its embed set to off)")
        _say("info", "resident: no longer preloaded " + "; ".join(f"{r.model} — {r.says()}" for r in gone)
                     + f": {reason}; left loaded until LocalAI needs the space")
    if not now and not ok and said != why:
        with _lock:
            _last_why = why
        if not gone:
            _say("info", f"resident: nothing preloaded — {why}")


# ---- a collection's own embedding waits for the preload after a start ------
#
# gutenberg on the node, 2026-11-25 09:40:55Z (München): the worker started at
# 09:40:28, its embed producer at :31, the keeper's first beat began loading
# thirteen models at :36 — and 24 s after the start one context of the
# collection's encoder was discarded for not reproducing its canary, on a card
# with 1,493 MiB free. The run's statements were set aside, embedding paused,
# and the gate — which could not load its own copy for lack of room either —
# ran again forty minutes later. Nothing wrong was written; forty minutes of
# a collection's embedding went to a race the worker made with itself, at
# EVERY start: a deploy restarts it.
#
# So a collection's own embedding (the backlog's, and its gate) does not
# start while the keeper is still loading after a START: the worker's first
# START_HOLD_S, or SETTLE_S after the node resumed from a mode that preloads
# nothing. Bounded twice — a keeper that never beats holds nobody past
# FIRST_BEAT_WAIT_S, and nothing is held past the window — and never a
# reader's question, which loads what it needs itself (app/ask/question_card.py).
# Later single reloads hold nothing: a hold at each would starve embedding
# under an eviction that repeats.

#: the window after the worker's start in which the preload's loads hold a
#: collection's own embedding
START_HOLD_S = 600.0
#: how long a start waits for the keeper's first beat before it stops waiting
FIRST_BEAT_WAIT_S = 120.0
#: when (monotonic) this process's keeper first beat; None before it
_first_beat: float | None = None


#: when (the wall's clock, as node_state's history keeps its times) this
#: process's keeper last beat; None before its first
_last_beat_wall: float | None = None


def _note_first_beat() -> None:
    global _first_beat, _last_beat_wall
    if _first_beat is None:
        _first_beat = time.monotonic()
    _last_beat_wall = time.time()


def _resumed_at() -> float | None:
    """When (wall clock) the node last turned from a mode that preloads
    nothing into one that does, if that was less than SETTLE_S ago; None
    otherwise (`_settling`, with its time)."""
    from app.store import node_state
    hist = node_state.mode_history()
    if len(hist) < 2:
        return None
    last, prev = hist[-1], hist[-2]
    at = float(last.get("at") or 0)
    if (last.get("state") in PRELOADING_MODES and prev.get("state") not in PRELOADING_MODES
            and 0 <= time.time() - at < room_timings.get("keeper_settle_s")):
        return at
    return None


def warming() -> bool:
    """Is the keeper loading models behind its beat now?"""
    with _lock:
        t = _warm_thread
    return t is not None and t.is_alive()


def holds_embedding(started: float, now: float | None = None) -> str | None:
    """Why a collection's own embedding waits for the preload now, in
    words; None when it does not. `started`: when (monotonic) the worker
    started."""
    t = time.monotonic() if now is None else now
    since = t - started
    recent = since < room_timings.get("keeper_start_hold_s")
    try:
        resumed_at = _resumed_at()
    except Exception:   # noqa: BLE001 — a history that does not read holds nobody
        resumed_at = None
    resumed = resumed_at is not None
    if not (recent or resumed):
        return None
    try:
        ok, _why = preloads()
    except Exception:   # noqa: BLE001
        return None
    if not ok:
        return None                       # this mode preloads nothing: nothing to wait for
    if _first_beat is None:
        if since < room_timings.get("keeper_first_beat_wait_s"):
            return (f"the keeper has not made its first beat yet ({since:.0f} s after the worker's start): "
                    f"it loads its resident models first")
        return None
    if resumed and (_last_beat_wall is None or _last_beat_wall < resumed_at):
        # THE SAME GAP AS AT A START, at a resume: the run mode is written,
        # the embed producers see it within two seconds, and the keeper
        # starts its loads only at its next beat. Until it has beaten once
        # SINCE the resume, nothing says whether loads are coming
        waited = time.time() - resumed_at
        if waited < room_timings.get("keeper_first_beat_wait_s"):
            return (f"the keeper has not made a beat since the node's resume ({waited:.0f} s ago): "
                    f"it loads its resident models first")
        return None
    if warming():
        return ("the keeper is still loading its resident models after "
                + ("the node's resume" if resumed and not recent else f"the worker's start ({since:.0f} s ago)"))
    return None


def _start_warm(missing: list[Resident], stop: Callable[[], bool]) -> list[Resident]:
    """The loads behind the beat, on ONE thread at a time: a beat that finds
    one running leaves the rest to the next beat."""
    global _warm_thread
    with _lock:
        if _warm_thread is not None and _warm_thread.is_alive():
            return []
        _warm_thread = threading.Thread(target=_warm_all, args=(missing, stop),
                                        name="resident-warm", daemon=True)
        t = _warm_thread
    t.start()
    return missing


def _warm_all(items: list[Resident], stop: Callable[[], bool]) -> None:
    """Each model not loaded, loaded, one after the other, through its
    caller's warm (bounded by its load bound; a cold start is logged by
    app/engines/model_load.py) — if it is still in the set, still not loaded, still
    in the budget (`plan`, made again before each load: the load before
    may have shown a size never seen), and the card has room for it under
    the reclaimer's line (`room`, read again before each load, since the one
    before changed it) — where it is short, made by unloading the models
    whose last real use is older than this one's (`_make_room`,
    app/engines/model_evict.py). `items` come in the budget's order, chat first
    (`beat`). The node's mode is asked again before each: a pause stops the
    loads at the next one."""
    for r in items:
        if stop() or not preloads()[0]:
            return
        with _lock:
            if r.key not in _last:
                continue                   # left the set meanwhile (`forget`, a beat)
            want = list(_last.values())
        if _loaded(r) is not False:
            continue                       # loaded meanwhile, or the runner cannot say
        try:
            p = _plan_now(want)
        except Exception:   # noqa: BLE001 — never the keeper: the beat's plan stands, the room check guards
            p = None
        if p is not None:
            _say_budget(p)
            if r.key not in p.fitting:
                continue                   # out of the budget now: loaded at its first request
        # OVER THE CARD (`OVER_THE_CARD_IN_QUERY_MODE`): its room only by paging;
        # a plan that could not be made: the mode's roles, on the side of caution
        over = (any(pl.over for pl in p.placed if pl.resident.key == r.key) if p is not None
                else bool(_over_roles().intersection(r.roles)))
        got = room(r)
        made = None
        if got is not None and not got.fits:
            # THE OLDEST REAL USE GIVES WAY, AND ONLY TO A MORE RECENT ONE
            # (operator, 2026-11-16; app/engines/model_evict.py): the room is made by
            # unloading the models last used before this one was — never one
            # used since, so a preload never evicts what is actively used
            made = _make_room(r, got, page_only=over)
        with _lock:
            t = _track.setdefault(r.key, _Track())
            short = got is not None and not got.fits and not (made is not None and made.fits)
            tell = short and not t.waiting
            t.waiting = short
        if short:
            if tell:
                _say("info", f"resident: {r.model} — {r.says()} — stays unloaded: the card has room for "
                             f"it only after space is given back ({got.says()})"
                             + (f"; {made.why}" if made is not None and made.why else ""))
            continue
        from app.engines import model_load as _ml
        _say("info", f"resident: {'bringing back' if r.model in _ml.parked(r.server) else 'loading'} {r.model} "
                     f"— {r.says()} ("
                     + ("parked: its weights are in host memory" if r.model in _ml.parked(r.server)
                        else "not on the card")
                     + (f"; {got.says()}" if got is not None else "")
                     + (f"; room made: {', '.join(made.parked)} parked" if made is not None and made.parked else "")
                     + (f"; room made: {', '.join(made.unloaded)} unloaded" if made is not None and made.unloaded
                        else "") + ")")
        t0 = time.monotonic()
        try:
            from app.engines import model_evict, model_use
            # a preload is no use of the model (app/engines/model_use.py), and its room
            # is made above: the cold-load hook does not make it again
            with model_use.not_work(), model_evict.room_made(r.server, r.model):
                r.warm()
        except Exception as e:   # noqa: BLE001 — a load never takes the keeper down
            _say("warn", f"resident: {r.model} — {r.says()} — not loaded after "
                         f"{time.monotonic() - t0:.1f} s ({type(e).__name__}: {str(e)[:200]}); "
                         f"tried again at the next beat")
            continue
        # A WARM THAT DID NOT PUT THE MODEL ON THE CARD IS NO LOAD: a parked
        # model's return the card refused (503 `no_room_on_device`: it stays
        # parked) and a load that failed without raising both end here with
        # the model not loaded. Marked as loaded, the next beat found it "off
        # the card again" seconds after its "load" and took a back-off and a
        # penalty on the budget for an eviction nobody made (the review of
        # 2026-11-25). It is asked again after RETRY_UNLOADED_S, no more.
        # Read NOW: the warm just changed what the runner holds
        try:
            from app.engines import model_load as _ml2
            _ml2.loaded_models(r.server, 0.0)
        except Exception:   # noqa: BLE001 — the last reading's word then
            pass
        loaded = _loaded(r)
        with _lock:
            t = _track.setdefault(r.key, _Track())
            if loaded is False:
                # ...asked again after RETRY_UNLOADED_S, DOUBLED at each repeat
                # up to BACKOFF_CAP_S: every try makes its room first, and a
                # load that keeps failing must not stop and reload its
                # victims every two minutes
                t.warmed_at = None
                t.fails += 1
                t.next_try = _now() + min(room_timings.get("keeper_retry_unloaded_s") * 2 ** (t.fails - 1), room_timings.get("keeper_backoff_cap_s"))
            else:
                t.warmed_at = _now()
                t.fails = 0


def _make_room_shown(want: list[Resident]) -> dict[str, Any]:
    """`[models] make_room` for `show`: the rule, and in "page" what it
    stands on — the host's memory against the floor, and LocalAI's reclaimer,
    which must be off (app/engines/model_evict.py)."""
    from app.engines import httpc, model_evict
    mode, floor, over_max = model_evict.rule()
    out: dict[str, Any] = {"rule": mode}
    if mode != "page":
        out["says"] = ("a load that does not fit unloads the model with the oldest real use "
                       "(`[models] make_room = \"page\"` pages idle models to host memory instead)")
        return out
    avail = model_evict.host_available()
    out |= {"host_floor_mib": floor // MIB, "host_available_mib": None if avail is None else avail // MIB,
            "context_reserve_mib": CONTEXT_RESERVE // MIB,
            "over_the_card_at_most_mib": None if over_max is None else over_max // MIB,
            "says": ("EMBED MODE (operator, 2026-12-02): a load unloads the models not really used in the last "
                     f"{room_timings.get('embed_recent_s') / 60:.0f} min, oldest first; what is still short pages — the models "
                     "used more recently stay loaded, the driver moving their idle memory to the host — never "
                     "beside work, never past the host's floor; the keeper preloads the embedders of the "
                     "collections embedding all, and nothing else (operator, 2026-12-17); idle past the line, "
                     "only an embedder is kept for its recent use"
                     if model_evict.embed_mode() else
                     "QUERY MODE (operator, 2026-11-25): no load unloads anything while the host stays above "
                     "its floor — the driver pages idle models' memory out and brings a model back when it is "
                     "used; no bound over the card but the host's floor. Any other mode: the file's rule. "
                     "LocalAI's memory reclaimer is turned off by the keeper while this holds"
                     if over_max is None else
                     "a load work is waiting on that does not fit unloads nothing while the host stays above "
                     "its floor: the driver pages idle models' memory out; the keeper's preloads unload as before")}
    notes = []
    if avail is None:
        notes.append("the host's memory cannot be read here: every load unloads as before")
    elif avail < floor + CONTEXT_RESERVE:
        notes.append(f"the host is under its floor plus a context's reserve now ({avail // MIB:,} of "
                     f"{(floor + CONTEXT_RESERVE) // MIB:,} MiB): a load unloads as before")
    for server in sorted({r.server for r in want}):
        try:
            r = httpc.get(f"{server}/api/settings", timeout=SETTINGS_TIMEOUT_S)
            on = r.json().get("memory_reclaimer_enabled") if r.status_code == 200 else None
        except Exception:   # noqa: BLE001 — unread: said
            on = None
        if on is not False:
            notes.append(f"{server}: LocalAI's memory reclaimer is "
                         + ("ON" if on else "not readable") + " — in this mode it must be off, or it unloads "
                         "the least recently used model whenever the card reads full "
                         "(deploy/vega/stage/localai_settings.py --platform <platform.toml>)")
    if notes:
        out["notes"] = notes
    return out


def _make_room(r: Resident, got: Room, *, page_only: bool = False):
    """`model_evict.make_room` for the preload of `r`: horizon its own last
    real use (never used: nothing used gives way to it); `page_only`: a model
    preloaded over the card, whose room is made by paging or not at all.
    Never raises."""
    from app.engines import model_evict
    try:
        return model_evict.make_room(r.server, need=got.needs, horizon=_last_used().get(r.key),
                                     for_what=f"the preload of {r.model}", exclude=(r.model,),
                                     page_only=page_only)
    except Exception:   # noqa: BLE001 — nothing made: the room check's word stands
        return None


def clear() -> None:
    """The set forgotten (a worker that stops): a load behind the last beat
    makes no other. Nothing is pinned to give back, nothing is unloaded; the
    budget's memory stays in its file for the next worker."""
    global _last, _out_said, _over_card_said
    with _lock:
        _last = {}
        _track.clear()
        _out_said = _over_card_said = frozenset()


def wait_warm(timeout: float) -> None:
    """The loads behind the last beat, waited for up to `timeout` (tests)."""
    with _lock:
        t = _warm_thread
    if t is not None:
        t.join(timeout)


# ---- the command line ------------------------------------------------------------

def served_now() -> tuple[list[Any], dict[str, str]]:
    """(the collections the node serves, {name: why not} for the others) as
    a command sees them, reading and creating nothing of the node's state:
    the files as the node loads them, its boot check read-only
    (`health._boot_refusals`), its paused collections peeked."""
    from app.engines import collections as collections_mod
    from app.node import health, node_show
    from app.store import node_state
    got = collections_mod.load_all(skip_unreadable=True)
    loaded, unreadable = got if isinstance(got, tuple) else (got, [])
    out: dict[str, str] = {}
    for bad in unreadable:
        name, why = (bad if isinstance(bad, tuple) else (str(bad), "does not load"))[:2]
        out[str(name)] = f"refused: {why}"
    refused = health._boot_refusals(loaded)
    paused = set(node_state.peek(node_show._paused, []))
    served = []
    for c in loaded:
        if c.name in refused:
            out[c.name] = f"refused: {refused[c.name]}"
        elif c.name in paused:
            out[c.name] = "paused (`node pause`)"
        else:
            served.append(c)
    return served, out


#: the whole set, read from the files, kept this long (a stale hit names a role a
#: moment old: the order it serves is re-read at the next room, never wrong for long)
WHOLE_SET_TTL_S = 10.0
_whole_read: list[Any] = [0.0, []]


def whole_set() -> list[Resident]:
    """EVERY MODEL THE NODE'S FILES NAME, WITH ITS ROLES, whatever the mode and
    the selection — for the room's order (app/engines/room_order.py), in any
    process: the web makes a question's room where no beat runs, and
    `current` is the worker's keeper's alone. The keeper's set where this
    process beats; else the files', as `show` reads them. [] unread."""
    with _lock:
        if _last:
            return list(_last.values())
    now = time.monotonic()
    if _whole_read[1] and now - _whole_read[0] < WHOLE_SET_TTL_S:
        return list(_whole_read[1])
    try:
        from app.hold import effective_config
        served, _not = served_now()
        modes = {c.name: _mode_shown(effective_config, c) for c in served}
        got = wanted(served, embed_mode=lambda c: modes[c.name], sw=switches(), embeds=True,
                     embedders_only=False, searched=None)
    except Exception:   # noqa: BLE001 — unread: no role known
        got = []
    _whole_read[0], _whole_read[1] = now, list(got)
    return list(got)


def show() -> dict[str, Any]:
    """`louise node resident show`: the switches as the node reads them, the
    mode and whether it preloads, the budget — the line, the margin
    (measured over the window, or the default) and what is left — and every
    model of the set in the budget's order: its rank and tier, roles and
    collections, whether the runner lists it loaded, its at-rest and largest sizes and
    what the budget counts, whether it is in the budget and why, when it was
    last used, and whether LocalAI has it pinned and by whom (never this
    keeper: an embed batch's pin, or the operator's). The worker's file
    (`state/resident-budget.json`) read, nothing written: the same `plan`
    the worker fills."""
    from app.hold import effective_config
    from app.engines import model_load
    from app.store import node_state, platform_config
    sw = switches()
    state = node_state.peek_worker_state()
    ok, why = preloads(state)
    served, not_served = served_now()
    modes = {c.name: _mode_shown(effective_config, c) for c in served}
    want = wanted(served, embed_mode=lambda c: modes[c.name], sw=sw, embeds=node_embeds(state),
                  searched=selected())
    holders = {(p["server"], p["model"]): sorted(p["holders"]) for p in model_pins.status()["pins"]}
    for r in want:
        model_load.loaded_models(r.server)       # this process's own reading: the sizes of what is loaded
    mem = read_memory()
    if not mem.total and want:
        card = _card()
        mem.total = card[0] if card else None
    p = _plan_now(want, mem)
    now = _wall()
    rows = []
    for pl in p.placed:
        r = pl.resident
        ids = model_load.loaded_models(r.server)
        away = model_load.parked(r.server)
        rows.append({"model": r.model, "server": r.server, "roles": list(r.roles),
                     "collections": list(r.collections), "switch": r.switch,
                     "rank": pl.rank, "tier": pl.tier, "tier_says": TIERS.get(pl.tier),
                     "loaded": None if ids is None else r.model in ids and r.model not in away,
                     "parks": r.model in model_load.parks(r.server),
                     "parked": None if r.model not in away else
                     {"host_mib": away[r.model][0] // MIB, "return_mib": away[r.model][1] // MIB},
                     "size_mib": None if pl.largest is None else pl.largest // MIB,
                     "rest_mib": None if pl.size is None else pl.size // MIB,
                     "counted_mib": pl.counted // MIB,
                     "in_budget": pl.fits and not pl.over, "over_the_card": pl.over, "why": pl.why,
                     "last_used": None if pl.last_used is None else
                     time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(pl.last_used)),
                     "pinned": model_pins.read_pinned(r.server, r.model),
                     "holders": holders.get(r.key, [])})
    samples = sum(1 for t in mem.peaks if t + room_timings.get("keeper_margin_bucket_s") > now - room_timings.get("keeper_margin_window_s"))
    out: dict[str, Any] = {
        "file": str(platform_config.platform_path()),
        "rule": "operator, 2026-11-08: \"It applies to any collection, on demand or all embedding "
                "preloads the model. Chat, speech, rerankers, madlad are preloaded too, nothing is "
                "evicted only because it's idle, only if space is claimed\" — preloaded, not pinned: "
                "the reclaimer evicts the least-recently-used model when space is claimed; preloaded "
                "only within the budget (2026-11-08), which unloads nothing; every searched "
                "collection's query encoder, an `off` one's included (2026-11-09)",
        "switches": {ASK: sw.ask, SPEECH: sw.speech}, "mode": state, "preloads": ok, "why": why,
        "make_room": _make_room_shown(want),
        "budget": {"says": p.says(), "threshold": p.threshold,
                   "line_mib": None if p.line is None else p.line // MIB,
                   "margin_mib": p.margin // MIB,
                   "margin": (f"measured: the peak of {samples} sample period(s) of "
                              f"{room_timings.get('keeper_margin_bucket_s') / 60:.0f} min in the last {room_timings.get('keeper_margin_window_s') / 3600:.0f} h"
                              if p.measured else
                              f"the default {DEFAULT_MARGIN // MIB:,} MiB: nothing measured in the last "
                              f"{room_timings.get('keeper_margin_window_s') / 3600:.0f} h"),
                   "context_budget_mib": p.reserve // MIB,
                   "context_budget": (f"{p.reserve // MIB:,} MiB kept beside the weights for the shared "
                                      f"context the on-demand models draw on (operator, 2026-11-24): "
                                      f"{p.context_says()}; never under {CONTEXT_RESERVE // MIB:,} MiB"),
                   "contexts_mib": {m: c // MIB for m, c in p.contexts},
                   "penalty_mib": p.penalty // MIB,
                   "penalty": (f"{p.penalty // MIB:,} MiB for the reclaimer's evictions of preloaded models, "
                               f"the last at "
                               f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(mem.penalty_at or 0))}; "
                               f"halved after each {room_timings.get('keeper_penalty_halving_s') / 3600:.0f} h without another"
                               if p.penalty else "none: no preloaded model evicted lately"),
                   "budget_mib": None if p.budget is None else max(0, p.budget) // MIB,
                   "taken_mib": sum(pl.counted for pl in p.placed if pl.fits and not pl.over) // MIB,
                   "median_mib": None if p.median is None else p.median // MIB,
                   "memory": str(memory_path())},
        "models": rows,
        "embed_off": sorted(n for n, m in modes.items() if m not in _embedding_modes()),
        "not_served": not_served}
    if sw.error:
        out["switches_note"] = sw.error
    return out


def _mode_shown(effective_config, c) -> str:
    """The embed mode as `hold config show` resolves it; the file's word
    when the state database cannot be read."""
    from app.engines import collections as collections_mod
    try:
        return str(effective_config._embed_mode(c)["value"])
    except Exception:   # noqa: BLE001 — one collection, not the show
        return c.embed_mode_default or collections_mod.DEFAULT_EMBED_MODE


def _embedding_modes() -> tuple[str, ...]:
    from app.engines import collections as collections_mod
    return collections_mod.EMBEDDING_MODES
