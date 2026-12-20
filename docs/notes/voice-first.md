# Voice first: the microphone's models never wait, and a question never waits for a ranker

*2026-12-20, architecture. The operator, typed in München's session (~15:23Z), after a stuck
speech backend blocked every load on the card for 15 minutes:*

> "So in general, if I enable the microphone, then the fucking voice activity detector and speech
> to text model have to be loaded right away, no matter what. And in query mode, I don't give a
> fuck, literally, about rankers and embedders if still I have to make my fucking query."

*and earlier the same afternoon: "despite this topic has been discussed many times, I still see
that the models have not the right priority".*

Two parts. **A** is the defect: one stuck backend stopped every load until an agent killed it,
which CLAUDE.md forbids ("LOUISE SURVIVES A CRASH WITHOUT AN AGENT"). **B** is the two priority
rules. A comes first: B gives nothing while one stuck call can still hold the card.

## 1. What happened (München's log, 2026-12-20)

| time (UTC) | what |
|---|---|
| 15:01:30 | `louise-speech-b70` load waited 21 s at the card gate |
| 15:02:09 | BackendLoader starts `llama-cpp-cpu-all … --addr 127.0.0.1:39623` for it |
| 15:05:09 | ERROR "Transcription failed … question.wav … context canceled": the operator's spoken question, query mode |
| 15:06:41 | group exclusivity evicts qwen3.6-35b, loads qwen3.5-9b (back to embed mode) |
| 15:11:30 | WatchDog "Model is busy for too long, killing it" `louise-speech-b70` |
| 15:12:00 | ERROR shutdown "context deadline exceeded"; then "model is not held by the loader … not tracking it again" |
| 15:11:42 → 15:21:47 | every load waits the gate's 5 min and is refused, "the device's other models were still computing" (qwen3.5-9b twice, vega-medcpt-query, a TTS) |
| ~15:21:50 | pid 171779 (ppid 9531, 99 % CPU for 19 min, `/dev/dri` open), killed by München on the operator's yes |
| 15:27:28, 15:27:48 | loads still refused after 5 min: the holder was `louise-translate-madlad`, pid 116591 (loaded 14:54:54), 86 % CPU for 33 min, no request München could see |
| 15:30:05 | München kills it; within seconds TTS answers 200 and medcpt-article loads |

Before it: the node's HARDWARE RESET at 14:15:10 ("data fabric sync flood", the third), and
between 14:47 and 14:58 about ten failed loads of `louise-speech-b70` ("rpc error: code =
Internal"). `llama-cpp-cpu-all` in both process names is NOT a CPU run: it is the one binary
upstream ships in every llama.cpp image (`run.sh`; ggml's registry dlopens the SYCL library
beside it). Both stuck processes were card models, each holding one core for half an hour. That
is how a SYCL host thread looks while it waits on a queue that never completes. So the likeliest
first cause is a card left in a bad state by the reset, and the code's part is what follows:
nothing bounds how long a hung call holds the card.

## 1b. What the node's readings say (München, §6, 2026-12-20 ~15:40Z)

- **Both microphone models are ON THE CARD.** Their backend is `louise-sycl-f16-llama-cpp-2e4a80fb0fc3`.
  The STT `louise-speech-b70` is parakeet tdt-0.6b-v3 f16 with silero and the diarizer as options,
  `park: true`, `GGML_SYCL_PARKABLE=1`. The VAD `audio-cpp-silero-vad` has no park.
  `resident.py`'s "speech to text and voice activity run on the CPU" is out of date.
- **THE FIRST CAUSE WAS A FULL CARD IN QUERY MODE, NOT THE RESET.** The card had no xe error from
  its boot (14:15:46) until 15:30:05. Between 14:47 and 14:58 the speech model failed to load 19
  times, every time OUT OF DEVICE MEMORY ("the device refused memory for a parkable buffer (0 of
  1310 MiB committed) … can't allocate 1371675136 Bytes"). The card then held the 35B, MADLAD (over
  the card, to be paged, by the rule of 12-08), the rerankers and the TTS. Paging did not make room
  for a buffer that has to be committed on the device.
- **MADLAD's process held a COPY-ENGINE job that never completed.** When München killed it,
  the GuC reset the engine ("Engine reset: engine_class=bcs … guc_id=16", 15:30:05, the only xe
  line since boot). A copy job is how the driver moves memory between the card and the host, so
  the hang came from paging on a full card. That is the hazard the card gate was built for,
  reached here by a model preloaded over the card. Both hung processes started at 14:54–14:55,
  40 minutes after the reset: they were not left over from it.
- **The hypothesis of §2.3 is NOT supported.** No reload or load of the speech model waited at the
  gate between 15:02 and 15:12. What held the forced stop for 30 s is not known. A3 does not
  depend on it: it signals the process before it takes any lock.
- **A1's reading works.** `/proc/<pid>/fdinfo`: every card process has an xe client with VRAM or
  GTT. The three CPU processes (17965, 129696, 374725) have no xe fd. One process (133029) had 3.9
  GB in GTT and 468 KiB in VRAM: paged out.
- `question.wav`'s length is lost, so A5's factor is still to be measured on new clips.

## 2. Why one stuck call stopped the card: four faults in the server (ours, v520)

Read in `/tmp/la520` (the live tree, 8ed4caee):

1. **THE GATE IS THE LOADER'S, NOT THE CARD'S.** `pkg/model/card_gate.go`: every model this
   loader starts is card-gated (`cardGatedModel`), a CPU backend too. So the microphone's models —
   which `app/engines/resident.py` says "run on the CPU and cost the card nothing" — wait at the
   card gate to LOAD (15:01:30, 21 s), and every call to them counts as "computing on the card",
   which holds back every card load for up to `LOCALAI_CARD_LOAD_WAIT` (5 min). The gate exists
   for one hazard (xe moving a computing process's memory resets the GPU). A process with no memory
   on the card cannot cause that hazard.
2. **A CALL ENDS WHEN ITS CLIENT GIVES UP, NOT WHEN ITS MODEL IS STOPPED.** The gate's unit is
   released when the gRPC call returns (`cardGatedClient`, `defer release()`). A call whose request
   has no deadline, sent to a backend that never answers, holds its unit for as long as the process
   lives. Stopping the model does not end the call. NOTHING BOUNDS IT, and nothing shows which
   model holds the gate: München could not see the call that MADLAD's process held.
3. **THE FORCED STOP WAITS FOR THE MODEL'S LIFECYCLE LOCK FIRST.** `ShutdownModelForce` →
   `shutdownModel` → `ml.operations.acquireContext(ctx, name, true)` within `forcedShutdownTimeout`
   (30 s): 15:11:30 → 15:12:00 is exactly that wait running out ("waiting to shut down model …:
   context deadline exceeded"). Nothing was signalled. HYPOTHESIS, to check against the log: the
   lock was held by a reload of the same model that was itself waiting at the card gate. That gate
   was held by the stuck call, and only the stop could have ended the call: a cycle that only the
   gate's 5-minute bound breaks, and then it starts again.
4. **A FAILED STOP DROPS A LIVE PROCESS.** `shutdownEvictedStopped`: after the error,
   `stillResident` asked the STORE, which no longer held the model at that address (the reload had
   replaced or removed the entry), so the watchdog stopped tracking the address. Nobody tracked the
   process any more: no busy-killer, no memory reclaimer, no restart. It kept computing until a
   person killed it.

**Why the transcription kept computing (München's question 1): not known yet; the card hung
after the reset is the likeliest cause (§1).** Two more candidates, in the code: Our llama.cpp
backend runs a transcription as a chat completion (`runTranscriptionAsCompletion` → `Predict`).
`Predict` waits with `rd.wait_for_all([&]{ return context->IsCancelled(); })`, so a cancelled
call returns and its task is cancelled between batches. A process at 99 % of ONE core for 19
minutes is neither of those:
- **(a) the audio's encoding**, one blocking `mtmd` call that checks no cancellation, on the CPU
  card;
- **(b) a runaway decode**: the synthetic request leaves the length at the model's default (-1,
  "the model's stop tokens / EOS handle termination"). An ASR model that loops never stops, and on
  one thread it fills its context very slowly.

The fix in A4 bounds both.

## 3. A — survives without an agent (server patches, v520 series; München builds on the operator's word)

- **A1. The gate covers the card, and only models that hold memory on it** (the microphone's
  models where they run on the CPU, as resident.py says they do). A model is card-gated
  when its backend's processes hold memory on the card, read from their DRM clients
  (`/proc/<pid>/fdinfo`, `drm-total-*`/`drm-memory-*` > 0). VeGa reads `device` from the same
  source (09 §9.3), so this is determined, not declared. A LOAD is gated unless the installed
  backend is a CPU variant (its gallery capability or name: `cpu`). Effect: the microphone's CPU
  models never wait at the gate and never hold a card load.
  *Not done: a per-device gate.* The node has one card, and that design would also need each
  model's device before its load.
- **A2. A call ends when its model is stopped.** The gated client gives each call a context that
  is cancelled when the model is stopped, parked or evicted (a `Done` channel on `Model`, closed by
  `deleteProcess` before anything else). The gate's unit is released when the stop is DECIDED,
  not when the process dies.
- **A3. A forced stop signals first and locks after.** The busy-killer (and any forced stop)
  sends SIGTERM to the process group without the lifecycle lock, then SIGKILL after 5 s. Only then
  does it take the lock to clean up the store. A load waiting on the lock is then refused (its
  model is gone) instead of holding the killer.
- **A4. No live process goes untracked: the reaper.** Every `CHECK` (the watchdog's beat), each
  child of LocalAI that is a backend (`run.sh`/`grpc-server --addr …`) and whose pid is in no store
  entry is an ORPHAN: it is said once with its pid, model and CPU time, SIGTERMed, then SIGKILLed
  after 10 s. A failed stop keeps the address tracked while the pid lives (`ProcessAlive`), and
  never trusts the store alone. *The standard:* a supervisor reaping what it no longer owns
  (systemd's `KillMode=control-group`, s6's `s6-svc -k`). *Not adopted:* running each backend in
  a cgroup of its own and killing the cgroup. That would need LocalAI's launcher to create cgroups;
  it is worth doing if a backend's grandchildren survive the process group.
- **A6. The gate says who holds it.** `GET /system` lists the gate's holders: model, pid, the
  call's kind and since when. A refused load's line names them too, not only "the device's other
  models were still computing". With A2 and A3 the hold is bounded by the busy timeout plus the
  5 s of A3. With A6 whatever holds the gate is visible without a guess.
- **A5. A transcription has an end.** The backend's synthetic request sets `n_predict` from the
  audio's length: at most `ceil(seconds × 12) + 64` tokens. Speech runs about 2.5 words a second,
  so this is about 4× the most a person says. When the cut is hit, the answer is flagged and the
  backend logs it. Nothing that ended normally changes. *Measured: nothing yet.* The factor is to
  be checked on the node's own clips (`question.wav` among them) before the build.

Tests (Go, `-race`): a CPU model's call does not hold a card load; a stop cancels a call in
flight and frees the gate at once; a forced stop with the lifecycle lock held by a gated load
still kills the process; an untracked child is reaped and a tracked one is not; a transcription
of a looping stand-in stops at its bound.

## 4. B — the operator's two rules

**B1. The microphone opens → VAD and STT are LOADED at once, in every mode, ahead of everything
else.** They are on the card (§1b), so being loaded at once means ROOM made at once. Their load
UNLOADS models of tiers 2 and 3 (and, in embed mode, the document encoder) until they fit. It does
not page: paging is what failed 19 times, and what hung MADLAD's copy job. With the card full and
nothing below tier 1 left, it unloads the over-the-card translation model before it fails.
- Today `transcribe.expect_clip` only PINS them (`speech.hold_ahead`): a pin keeps a loaded
  model, it loads nothing. In embed mode they are not in the preloaded set, so the first clip
  paid the load (paging +120 s, then the gate).
- Change: `expect_clip` also STARTS their warm (`resident._speech_warm`, the same one minimal
  request) on a thread of its own, at once, in every node mode but paused. It never queues
  behind the keeper's beat or another warm. With A1 these models are outside the card gate, so
  nothing on the card makes them wait.
- In embed mode the encoder keeps the card. VAD and STT are on the CPU and the worker's parse
  pool yields CPU to them: `dispatch`'s existing activity ping already counts an open microphone
  as a reader (`/ask/active`).
- `resident.py`'s comment and its tier table are corrected: speech is on the card, tier 1.

**B2. Query mode: the question's path first; rerankers and encoders give way.**
- The tiers in query mode (`resident.TIER_OF`, a table): **1** chat, translation, text to
  speech, speech to text, voice activity; **2** rerankers, query encoders; **3** document
  encoders. Today rerankers sit in tier 1 beside speech, and query encoders in tier 2.
- Room is made from the bottom: a tier-1 load UNLOADS tiers 2 and 3 when the card is short,
  never the reverse, and query mode's "page" rule (`model_evict.rule`, operator 11-25) stays for
  the loads below tier 1. *Open, the operator's:* the translation model preloaded OVER the card in
  query mode (12-08) is the model whose paging hung today. It is not changed here. §7 shows what
  it costs.
- **A question never waits for a ranker.** Is the reranker loaded when the search needs it? If
  not, its load starts, and the search waits for it at most `RERANK_WAIT_S`. Past that, the hits
  go unreranked (the fallback that exists: `reranked: false`) and the page says so. The question
  goes on. This is a quality decision, so it is the operator's (§7).
- The query encoder is ON the path (no search without it), so it keeps its place: it loads when
  the question needs it, but it never takes room from a tier-1 model that is loaded.

## 5. What it changes, by test

| rule | test |
|---|---|
| A1–A5 | Go specs in `pkg/model`, as above |
| B1 | `expect_clip` starts both warms at once in embed, query and custom mode, none when paused, on a thread that does not wait for the keeper |
| B2 tiers | `resident.TIER_OF` in query mode: speech above rerankers; a tier-1 load pages tier 2 first |
| B2 wait | a question whose reranker is not loaded within `RERANK_WAIT_S` answers unreranked and says so |

## 6. Owed from the node before the build (München)

1. `louise-speech-b70`'s and the VAD's model YAMLs: on the card or on the CPU? (resident.py says
   the CPU; the name says the B70.)
2. Every LocalAI log line naming `louise-speech-b70`, 15:02–15:12. Was there a reload or a load
   waiting at the gate for it (the hypothesis in §2.3)?
3. `question.wav`'s length, and the model's `n_predict`/`threads` as loaded.
4. Whether the card answered normally between the 14:15 reset and 15:30: the speech load's ten
   "Internal" errors, `dmesg` for xe after the boot. A card hung by the reset needs a reboot rule,
   not code.
5. Every live backend's `/proc/<pid>/fdinfo` DRM lines once, to set A1's reading against the real
   processes: card models > 0, CPU models 0.

## 7. Decision for the operator

**What it is:** in query mode, when a question needs the reranker and it is not loaded, does the
question wait for it, or go on without it?

| choice | effect | pros | cons |
|---|---|---|---|
| A. go on after `RERANK_WAIT_S` = 3 s (recommended) | the answer starts; the hits are as the search fused them; the page says "not reranked" | no question waits for a ranker; your words | that answer's order is worse (titles MRR 0.720 fused against 0.782 with the catalogue rule after the reranker) |
| B. always wait (today) | the answer waits for the load | the best order every time | a cold reranker costs 5–24 s, and more behind other loads |

If the operator says nothing: A, at 3 s.

## 8. No silent CPU run (operator, 2026-12-20 ~16:00Z, relayed by München)

Verbatim: "The difference between paging and parking of a model, and when can happen, or if can
happen, that a model is silently run in CPU. It is something that, unless explicitly asked for to
use CPU to run a model, shouldn't happen, or better, shouldn't be allowed by design."

**Paging and parking: neither one runs a model on the CPU.**
- *Paging* is done by the driver (xe), not by us. When the card is overcommitted, the driver moves
  an idle model's card memory to host memory, and moves it back at the model's next use. The model
  stays loaded and still computes on the card; the host only stores its bytes. It happens only
  under query mode's "page" rule (`model_evict.rule`, operator 11-25) or embed mode's ≤30-minute
  rule. Its cost is 0.2–0.4 s on a small model's next request and 1.3–1.8 s on the 35B. Its hazard
  is today's: on a FULL card the copy job can hang (§1b).
- *Parking* is ours (an engine patch, `GGML_SYCL_PARKABLE`, `park: true`). The model deliberately
  gives back the card memory of its weights and keeps its process. The next request copies the
  weights back to the SAME addresses: the same bytes, ~15 ms (parking-prototype.md §4a).

**How a model can run on the CPU today without anyone saying so.** München's reading is right,
checked in the code:

| # | Path | Covered today? |
|---|---|---|
| 1 | **The whole process.** The card is missing, failed or reset, so llama.cpp or torch finds no device and loads everything on the CPU. | Covered only for VeGa-wrapped models: `vega_wrapper.placement_holds` + `device_on_*` with `ON_CARD_SHARE` 0.25. **Not covered** for the unwrapped models: speech, Parakeet, silero VAD, OmniVoice TTS, MADLAD, the rerankers, the chat models. |
| 2 | **A part of the graph.** An op the SYCL device declines is run on the CPU by ggml's scheduler, inside a card run. It shows as `graph splits = N` > 1 in the load log. | **Not covered anywhere.** Measured by hand only (parakeet: 3 splits → 1, vision 262 → 1, `GGML_SCHED_DEBUG=1` on twins). |
| 3 | **Layers left on the host** by llama.cpp's memory fit (on by default). | Covered by the files: the fit places layers only when `gpu_layers` is unset, and every card file sets 999 (fit_report.h `gpu_layers_from_request`). A test should hold it. |

**The rule, as the design states it:** a model runs on the CPU only where its file says so — a CPU
twin, `device:cpu`, a hidden device, or `no_op_offload`, the same reading as `declared_placement`.
Everything else that loads off the card FAILS, loudly, by name.

- **N1 (server, beside A1).** After every load whose file puts the work on the card, the server
  reads the backend's `/proc/<pid>/fdinfo` (A1's reading). The process must hold an xe client whose
  VRAM grew by at least `ON_CARD_SHARE` of the weights file. Otherwise the load fails ("asked for
  the card, holds none") and the process is stopped. This covers path 1 for every backend, wrapped
  or not. It is read at load time, not later: paging moves VRAM to GTT by design.
  *Con:* one more refusal path — a card that has just reset refuses loads until it is back, where
  today they ran slowly on the CPU. That refusal is the operator's rule.
- **N2 (server).** At load, the backend's `graph splits = N` is read from the llama.cpp log, and
  the CPU-assigned ops by name where the build can list them. The model file states the measured
  number (env `LOUISE_GRAPH_SPLITS=N`, a YAML change per model, each measured first with
  `GGML_SCHED_DEBUG=1`). A load with more splits than stated fails. A file with no stated number
  is refused once N2 is live, so every card model must be measured before then.
  *Pro:* it covers path 2, and a new engine that loses a SYCL op fails at load instead of slowing
  silently. *Con:* one measurement per card model before N2 can be switched on, and per-model YAML
  changes, each on the operator's word. Zero splits are not the target: the token-embedding lookup
  stays on the host by design (`ON_CARD_SHARE`'s comment), so the rule is "exactly the measured
  set".
- **N3 (test).** A test over `deploy/vega/stage/models/` refuses a card file that leaves
  `gpu_layers` unset or below the model's layer count. That holds path 3.
- The torch backends (MADLAD, the MedCPT rerankers, DAR's card copy) name their device; N1's
  fdinfo reading covers them as it covers llama.cpp.

Standard: none fits as a whole. Kubernetes' device plugins and NVIDIA's `--gpus` refuse to start a
container without its device, which is N1's rule at process level. Not adopted: they assume a
device per container, and LocalAI starts every backend in one container.

## 9. The memory policy read from 1,821 uses (München, 2026-12-20, `tools/measure/paged_or_parked.py`, admin traces 12-11..20)

Each row gives the time from the ask to the first useful output, median / p90, in ms.

| Model | resident | paged | parked | cold |
|---|---|---|---|---|
| vega-bge-m3 | 161 | 1,119 / 2,397 (38) | **11,787 / 18,697 (7)** | 18,043 |
| 35B chat | 1,316 | 2,084 (135) | — | 39,726 (32) |
| TTS | — | 3,187 (15) | — | 10,870 (37) |
| VAD | 38, **p90 1,999**, max 3,544 | — | — | — |

The query encoders are met cold at 15–22 s each.

**9.1 A parked model's return waits at the card gate — that is the ~10 s, read in the code.**
`park.go` un-parks through `loadOnCard`, the gate's WRITER, so the return waits until no request
runs on ANY model. In embed mode an encoder batch is always running; in query mode it is the 35B's
answer stream. Paging is not gated at all (card_gate.go: the driver bringing back a moved-out
model's memory "the server does not see"), and that is why a paged model comes back in ~1 s while
a parked one takes ~11 s. The lab's 15.5 ms was measured with nothing else running. The same writer
preference holds back every request that arrives behind a waiting load or un-park, which is the
likely cause of VAD's p90 of 2 s while it was resident (row 4).
- **G1 (server).** The gate exists because a load that needs MORE room than is free makes the
  driver move a busy process's memory, and that resets the device (§1b's hang is the same family).
  A load or un-park whose size fits in the card's FREE memory moves nobody. So it takes ONE unit (a
  reader) and a short fitting-load mutex, so that two fitting loads cannot together overflow. Only
  a load that does not fit takes the writer side.
  - Free memory is the xe memory-region query (`DRM_XE_DEVICE_QUERY_MEM_REGIONS`), the reading the
    app's `gpu_memory.py` already makes. An un-park's size is its parked buffers, which park.go
    knows.
  - *Pro:* parked returns should come back to about their copy time, and VAD stops queuing behind
    loads that fit. *Con:* it relies on the free reading being true at the moment of the load. A
    load started from outside the server breaks it. Each fitting load also reserves its size until
    it is done.
  - *Test:* a gate test shows a fitting un-park passing beside a running request, and a load that
    does not fit still waiting.
  - To confirm on the node first: the "A load waited for the device's other models to be idle"
    lines (≥1 s) for bge-m3's seven parked returns.
- **B1 changed accordingly.** Once G1 is in, the microphone makes its room by PARKING tiers 2–3,
  not by unloading them. Their return would then cost a copy instead of 15–22 s, and parking needs
  no paging copy on a full card. Until G1 is in, B1 stays as §4 wrote it. Parking needs `park:
  true` in each model's file, which is a YAML change on the operator's word.

**9.2 Cold loads are the tail.** Every unload of a model that comes back costs 10–40 s, where a page
costs ~1 s and a park (after G1) less. The traces do not say WHO unloaded each model before its
cold load: LocalAI's idle watchdog, the app's eviction, a concurrency group, a restart, or the
14:15 reset. The design waits for that column (asked of München). The likely rule, once it is
read: nothing that comes back within the hour is unloaded while it can be parked or paged above
the host floor.

**9.3 Two chat models in one group.** The 9B (embed mode) and the 35B (query mode) exclude each
other, so every switch of mode is a ~40 s cold load (n=12 and n=32). This is the operator's rule
("Not more than one chat model is loaded at a time, make it permanent"), and the choice goes to the
operator.
**DECIDED (operator, 2026-12-20 ~16:30Z, relayed by München, verbatim):** "The mode switch is not
time critical as long as the switch of the modes happens in a clean way. The switch timing is not
critical." So the one-chat-model group stays, and the switch's ~40 s is accepted. What a CLEAN
switch requires, and where each requirement lands:
- **No answer cut.** Today a busy group member is not stopped: it goes under the card gate once it
  is idle (`enforceGroupExclusivity` with the gate on). Kept, with a test.
- **No stop that hangs or leaves a process.** A3 (signal first, lock after) and A4 (a reaper for
  untracked backend children). Today's MADLAD and speech orphans held the card for ~15 min.
- **No gate held by a dead call.** A2 (a stop cancels its model's calls) and A6 (/system names the
  gate's holders).
- **S1, a check after the switch (app).** When the keeper's first round in the new mode ends, the
  card's xe clients (A1's fdinfo reading) must be exactly the processes LocalAI tracks, and the old
  mode's chat model must be gone. The System page says "switched cleanly", or names each process
  left over. A leftover is stopped by A4's reaper, not by hand.


**9.4** The reranker is met paged 198 times of 283 (2.9 s against 1.7 s resident). MADLAD is met
paged 179 times of 256 (no timing recorded). Both are as the page rule intends.

## 10. What unloaded each cold model (München's readings, admin traces 12-11..20, 251 cold uses)

- ~60: the model was already gone when the question began. TTS alone 18 times.
- ~45: no victim was found and the load went in cold.
- ~35: the app's eviction, including the 35B for MADLAD and for the TTS, and MADLAD for the 35B.
- ~25: the keeper's budget ("not preloaded").
- ~12: gone. 4: after a restart.
- **None**: LocalAI's idle watchdog. The fault is the APP's room-making, not the server.

The parked-return proxy agrees with §9.1. bge-m3's two fast parked returns had 2 room decisions in
their question; the five slow ones had 3–5, so other loads were deciding room at the same moment.

**10.1 A DEFECT: a question unloads a model it uses again later in the same chain.** 12-17
19:52:32: "unloaded louise-chat-qwen3.6-35b-a3b (last used 0 min ago, 23,796 MiB) for
louise-translate-madlad — 8,005 MiB needed, 3,516 free". The next answer paid ~40 s.
- **Why, from München's readings of 12-17.** No room decision of any question names that load:
  every one recorded that evening carries `question: true`, and the event sits in a trace window
  that began a second after it. No answer or search chain had been live for ~35 s. MemAvailable was
  ~20 GB against a 12 GiB floor, so the 23.8 GB page was refused. So a load that was NO question's
  (MADLAD put back after the TTS's load had unloaded it at 19:51:32) went to the oldest-use rule,
  and its horizon held the 35B as fair game. Which caller it was cannot be read: the worker's log of
  12-17 went with today's redeploy. It was not the keeper's over-the-card preload, which only pages
  (`page_only`). **The fix does not depend on which caller it was.**
- **B3, BUILT (`model_evict.CONVERSATION_S`, 5 min).** In query mode, a load that is not a person's
  question's (not `question`, not `preempt`) never unloads a model used in the last five minutes.
  It pages, or it waits and is deferred. A person's question pre-empts as before, and embed mode and
  custom mode are unchanged.
  - **Diagnostic, BUILT.** Every "card: unloaded …" line now ends "asked by <a person's question |
    work outside a question | Louise's own load>, thread <name>, pid <pid>", so the next such unload
    names its caller.
  - *Pro:* no 40 s reload of a model the conversation is using. *Con:* such a load waits or is
    deferred on a full card. A MADLAD put back after a TTS load then comes at the next question,
    which loads it cold if nothing else gives way.
  - *Tests:* tests/test_model_evict_page.py, four tests under "B3".

**10.2 VAD timed out four times on 12-17**, beside other loads ("unloaded MADLAD, the reranker …
for omnivoice" at 19:51:32). Each time the whole clip went to the STT, which took ~12 s against the
fraction a VAD-cut clip takes. G1 (a request no longer queues behind a load that fits) and B1 (the
VAD loaded and protected from the moment the microphone opens) are the fixes. B1's protection must
also hold against the TTS's load, which §4 did not say: it does now.

**10.3 TTS met cold 18 times at a question's start.** It is tier 1 in query mode (B2), so once B2 is
in it stays loaded, or parked, between questions, and is no longer the first thing to go.

## 11. No useless idle time (operator, 2026-12-20, relayed by München, verbatim: "And of course, any useless idle time must be removed.")

Every wait München listed was read in the code, `app/node/worker_models._mode_models` and the
modules it calls. Most of them already END ON THEIR CONDITION; their figures are bounds, not
waits. What is spent for nothing:

| Wait | What it does | Idle spent for nothing | Fix |
|---|---|---|---|
| The answer wait, 120 s | Polls once a second while a call runs anywhere on the node | ≤ 1 s per switch | W1 |
| The room, 240 s | Polls every 5 s while a call runs, a load is in flight, or the room was refused | **≤ 5 s per poll**, after the condition is already met | W1 |
| The settle after the unload, ≤ 10 s | Polls every 0.5 s until the card shows the memory back | ≤ 0.5 s | none |
| Embed mode's late load, +120 s | A bound on a question's wait beside embedding, polled every 1 s (operator 12-17: "a late load … shall be absolutely tolerated") | ≤ 1 s | none |
| **The claim linger, 300 s** | Corpus work stays aside for 5 min after a question's last step, page ping included (operator 11-09, spec 6) | **Up to 5 min of corpus work per question when the reader has already closed the page** | W2 |
| **The card gate, 5 min** | A load waits until no request runs on any model. It is a bound, but a call that never returns (12-20: MADLAD's hung copy job) holds a unit until the bound | **Up to 5 min per load beside a hung call**, and parked returns wait behind every running call (§9.1) | A2 + G1 |

- **W1, WAKE ON THE CONDITION, NOT ON THE CLOCK — BUILT (operator, 2026-12-20: "I agree changing the check from 5 seconds to 0.25 seconds"; `worker_models.MODE_WAKE_S`).** The switch runs in the worker, and the calls it
  waits on run in the web process, so an in-process event cannot see them end. The claims are
  rows in `state/node.sqlite`.
  - Fix: the polls read the claim every 0.25 s, a SQLite read of microseconds. The room is still
    remade at most every 5 s, because `make_room_for` reads `/system`. The 5 s figure is then the
    pace of making room, not of noticing that a call has ended.
  - *Pro:* ≤ 0.25 s of idle instead of ≤ 5 s. *Con:* ~20 more SQLite reads a second during a switch.
  - Standard not adopted: SQLite has no cross-process notify. A Unix socket from the web process
    would push the end of a call; not worth its code for a few seconds a switch.
- **W2, A PAGE THAT CLOSES ENDS ITS READER'S LINGER.** The Ask page sends
  `navigator.sendBeacon('/ask/left')` on `pagehide` (the W3C Beacon API: delivered while the page
  is unloading). The linger is then held PER READER, not as one maximum for the whole node: one
  reader leaving never shortens another's. Corpus work resumes when no reader's linger is left. A
  page that does not say it left (a crash, a lost network) keeps the 300 s, as today.
  - *Pro:* the corpus is no longer idle for 5 min after a reader has left. *Con:* the linger moves
    from one value to one per reader, which touches `dispatch` (claims, `question_held`) and their
    tests. A reader who closes the page and opens it again at once finds the corpus back at work:
    their first request makes it stand aside again, as it does today after five minutes.
- **The gate:** A2 (a stop cancels its model's calls; a call with no answer within the watchdog's
  busy bound is cancelled and named) and G1 (§9.1) remove its idle. Nothing else is added.

## 12. Paging, parking and reads from host memory (the operator's questions, 2026-12-20)

**12.1 What the driver moves.** The xe driver (TTM) moves whole BUFFERS, not 4 KiB pages. Our engine
cuts a model's weights into buffers of at most 2 GiB (model_evict's docstring, measured 11-24). So a
paged model is partly on the card, ≤ 2 GiB at a time — not all or nothing, but not page by page
either.
- A MoE's expert tensors hold all the experts of a layer in one tensor. A buffer therefore holds
  many experts, and one active expert brings the whole buffer back. The MoE advantage
  (paged-or-parked.md) is smaller than "only the active experts' pages".
- The driver brings a buffer back at 2.4–3.4 GiB/s (models-beyond-the-card.md §5.1). A park's
  return copies at 16.2 GiB/s. Per byte, parking is the faster copy. Today's slow parked returns
  (11.8 s median) are the card gate's wait (§9.1, G1), not the copy.

**12.2 Who cannot page, and why** (the code and the measurements):

| Case | Why |
|---|---|
| Any load while another model computes | Our rule: moving a busy process's memory resets the device (GuC timeout, DEVICE_LOST 11-30). A rule about the moment, not about the model. |
| A model whose page would take the host below its floor (12 GiB of MemAvailable) | The 35B (23.8 GB) with ~20 GB available on 12-17: it was unloaded instead. |
| `park: true` models (GGML_SYCL_PARKABLE: today louise-speech-b70, bge-m3) | A parkable buffer is COMMITTED on the device ("0 of 1310 MiB committed" × 19, §1b). Its load does not make the driver page others; it fails. Why the commit does not evict is not read yet. |
| Memory allocated as GGML_SYCL_USM_SYSTEM | Measured 11-24: such pages do not make room for a neighbour. |
| Gate twins | `no_page`, by design: their measurement must not page beside the main load. |
| Embed mode | Pages only what its 30-minute line leaves short, and at most 3 GiB over the card (operator 12-02). |
| The torch backends (MedCPT rerank, DAR's card copy) | Not measured. |

**12.3 Can a model compute from host memory, silently? NOT KNOWN, and it is not measured.**
- When a paged buffer is needed, the driver normally moves it back before the job runs. That is
  the 0.2–0.4 s seen on a small model, and 1.3–1.8 s on the 35B.
- Where the card cannot take it back, a buffer allowed both placements may stay in system memory
  (GTT), and the card then reads it across PCIe. Whether xe does that for our buffers, rather than
  evicting another, failing or waiting, has not been observed either way.
- It would be silent today. Nothing compares a model's GTT bytes DURING a request with its speed.
- **M1 (measurement, München's, read-only).** During requests, read each answering process's
  fdinfo `drm-resident-gtt` and `-vram0`, beside its tokens/s. A model that answered while more
  than 256 MiB of its rest bytes stayed in GTT is "computed from host memory". Its tokens/s,
  against its resident median, gives the cost.
- **M1's rule, once it shows the case exists.** The trace marks the use, and the System page says
  so, by model.

**12.4 Bring back, or read in place.** The rule is a comparison of two times:
- bring back: (bytes to bring back ÷ return rate, 2.4–3.4 GiB/s paged, 16 GiB/s parked) + the
  cost of what is pushed out to make room (its own later return, if it is used again);
- read in place: bytes read per request × passes ÷ PCIe read rate (≤ the measured 16 GiB/s host
  to card).

A chat answer reads all its active weights once per token, hundreds of times, so it always brings
them back. An encoder's single short query reads its weights once, so for one query, reading in
place can be cheaper than bringing back a large model. That is the only case where in-place
reads could win.

**The app cannot choose an in-place read today: the driver decides placement.** What the app does
choose is whether room is made before the request. Making room means parking or paging an idle
model, so that the driver brings the weights to the card. That is the lever, and the rule above is
how it should decide. Until M1 measures in-place reads, the default stays: make room, bring the
weights back. Standard read, not adopted: xe's preferred-location madvise (`DRM_XE_VM_MADVISE`,
newer kernels) would let a buffer be pinned to VRAM or host. Adopting it needs a kernel and engine
change, and pays only if M1 shows in-place reads happen.

**12.5 München's readings (admin traces 12-11..20, read-only; time to first output only, since the
traces carry no tokens/s).** In each pair below, the first figure is with more than 256 MiB above
the model's floor still in host memory AFTER the answer; the second is with the model whole on the
card.

| Model | Still partly in host after | Whole on card |
|---|---|---|
| 35B (MoE) | **1,376 ms** median, n=78, up to 6.75 GB left out | 2,970 ms, n=176 |
| bge-m3 | 769 ms | 103 ms |
| medcpt-query | 426 ms | 66 ms |
| qwen3-4b | 2,482 ms | 231 ms |
| nemotron-1b embed | 654 ms | 141 ms |
| nemotron-1b rerank | 2,831 ms | 1,747 ms |

- **The MoE:** what stays out is what the answer did not touch (its idle experts' buffers). No sign
  of a slow path.
- **The dense models pay 5–10×.** A dense pass touches every weight, so bytes still in host AFTER
  the answer mean one of two things: the weights were READ IN PLACE across PCIe (the silent path of
  §12.3), or the probe's "after" reading (up to 1 s old) predates the bring-back. The costs fit
  both: bringing back ~1 GB at 3 GiB/s is ~0.33 s, and bge-m3's gap is 0.67 s. **Not settled.**
  The live M1 (fdinfo at the start and end of each request, plus tokens/s) settles it. München arms
  it on the operator's next query session.
- **Whichever it is, the rule of §12.4 already decides for the dense models.** A query encoder or a
  reranker met partly paged costs 0.3–1.1 s more. In query mode the room-making should give those
  models (tier 2, B2) their room before the question needs them, by parking or paging a model the
  conversation is not using, as it does for chat.

**12.6 THE PARKABLE COMMIT DOES NOT MAKE THE DRIVER PAGE (read in the code, München).** The engine
patch (0015, `ggml_sycl_parkable_mem::commit`) reserves a virtual range and maps
`sycl::ext::oneapi::experimental::physical_mem` into it piece by piece. Ordinary weights come from
the plain device malloc. On an overcommitted card, the plain malloc makes the driver page others
out; the physical commit fails at its first piece with OUT_OF_DEVICE_MEMORY, and the xe log has no
eviction line (14:47–14:58). So:
- **A park: true model's LOAD, AND ITS UN-PARK, need room that is really FREE on the card.** Room
  made by paging (an overcommitted card) is not enough. This is the 19 speech failures, and it
  would fail every un-park on a card that paging has filled.
- **P1 (app, `model_evict`).** For a model whose file says `park: true`, room is made by GIVING BACK
  — parking or unloading another model (`no_page`, as for a gate's twin) — never by paging. G1's
  free reading tells whether it is there.
  - *Pro:* the parkable model loads and returns instead of failing. *Con:* it unloads or parks
    where paging would have kept everything resident.
- **P2 (engine), as an alternative:** where the commit is refused, a piece is taken from the plain
  malloc instead, and the model stays loaded but is no longer parkable.
  - *Pro:* the load never fails for this reason. *Con:* the model silently loses its park, and an
    engine patch costs every run its gate.
- **Recommended: P1.** It is the app's own rule, needs no engine build, and says what it did. P2
  would hide a choice inside the engine.
- A deliberate test on a copy (a parkable load into a card filled by paging) confirms the driver
  side. That is München's, read-only, on the operator's word.


## 13. B1 corrected by the operator (2026-12-20 ~17:05Z, relayed by München, verbatim)

"Hey, maybe I've been too abrupt. So when I said that when the microphone is activated to make room
for the voice activity detector and the speech to text, other models have to be unloaded. No, do not
unload the models as long as you can either page or park them. And of course, because of the cost,
unloading the 35 billion is really the last resort. You literally unload anything else before
reaching that point. If you have to, of course. That's it."

**B1, as it now stands.** The microphone opens, and VAD and STT load at once, in every mode. Their
room is made in this order:
1. park every idle model that can park;
2. page what can page, within the host floor;
3. only then unload, oldest use first, **the chat model (the 35B) after every other model.**

This replaces §4's "unloads tiers 2–3" and §9.1's "until G1, unload".

**The catch, from §12.6.** louise-speech-b70 is itself `park: true`. Its weights are committed as
physical memory, and that commit does not make the driver page anyone out. So step 2 cannot make
room for the STT: only steps 1 and 3 can. Paging does work for the VAD (plain malloc). As things
stand, on a card full of idle non-parkable models, the STT's room is made by unloading. The
operator's order is kept, but its middle step does nothing for this one model.

**The choice this leaves (the operator's): the speech model's file.**

| | Pros | Cons |
|---|---|---|
| **A. Take `park: true` off louise-speech-b70** (a YAML change) | Its load pages others like any plain model: steps 1–2 make its room and nothing is unloaded | It can no longer be parked. It is 1.3 GB, so parking it saved little. It is a new run of the model, so its gate runs again. |
| B. Keep it parkable | No YAML change | Its room needs truly free memory: parking others, then unloading. The 19 failures of 14:47 become unloads instead. |

Recommended: A. If the operator says nothing: B, today's file.

**The 35B last, everywhere.** The same order holds for every room the app makes, not only the
microphone's: `model_evict.eligible` sorts the chat model of the current mode after every other
model. A person's question that needs the 35B protects it already. This puts it last for everyone
else.


## 14. The one rule: the cheapest set of moves to bring back (operator, 2026-12-20 ~17:10Z, relayed by München, verbatim)

"So the options are anyway page or park, whatever fits better. These are the first options before
unloading. And when you have to resort to unloading, the 35 billion, of course, is the last choice
for unloading. So to say, if the choice is between unloading the 35 billion or unloading anything
else, then you unload anything else. I mean, that's the worst scenario, to unload the 35 billions.
The background is to have the combination that has the lowest cost to bring back what you are
moving out to make room."

This supersedes §13's fixed order with ONE rule, for EVERY room the app makes:
- Choose the moves (park, page, or unload, per model) whose total cost to BRING BACK is lowest.
- Park or page, whichever is cheaper for that model, always before any unload.
- When an unload is unavoidable, every other model goes before the 35B.

**R1, the cost of a move.** The cost of moving model *m* out in state *s* (parked, paged, cold) is
`bring_back(m, s) × use(m)`.
- `bring_back` is the median time to first output when the model was met in that state, measured
  per model from the admin traces (`tools/measure/paged_or_parked.py`, München's figures of
  12-20):

  | Model | paged | parked | cold |
  |---|---|---|---|
  | bge-m3 | 1,119 | 11,787 (before G1) | 18,043 |
  | 35B | 2,084 | — | 39,726 |
  | TTS | 3,187 | — | 10,870 |
  | qwen3-4b | 2,634 | — | 16,035 |
  | medcpt-query | 426 | — | 15,715 |
  | nemotron-1b embed | 886 | — | 22,533 |
  | nemotron rerank | 2,928 | — | 7,992 |

  Unmeasured, a model's cost is estimated from its size: paged at 3 GiB/s, parked at 16 GiB/s
  plus 0.3 s, cold at its last measured load. An estimated cost is said as one.
- `use(m)` weighs how soon the model comes back. A live question's chain uses it next: 1. Used in
  this conversation (CONVERSATION_S, B3): 1. Otherwise it decays with idle time, as below.
- **The algorithm is GreedyDual-Size (Cao & Irani, 1997),** the standard for caches whose objects
  differ in size and in the cost to fetch them again. Each model holds `H = L + cost/size`. The
  victim is the lowest H. L rises to the victim's H, so idle models age, and a use resets that
  model's H. Ours adds two constraints on top:
  1. a park or page is always tried before any unload;
  2. the chat model of the mode is unloaded only when nothing else can be.

  Not adopted: an optimal solver over all subsets (a knapsack). It pays only with many models to
  choose from, and a card holds about ten.
- **Which move a model can take:**
  - PARK: `park: true` and its run admitted;
  - PAGE: a plain-malloc model, the load that needs room is a plain malloc too (never for a
    parkable commit, §12.6), within the host floor, never beside work;
  - UNLOAD: always.

  A park gives real free memory; a page gives none until the driver moves the bytes.

**What R1 replaces.** `model_evict.eligible`'s order (oldest real use first), the fixed `page`
rule of query mode, and §13's list all become R1's costs. Every room-making that is not the
operator's own rule — B3's conversation, embed mode's 30-minute line, the host floor, nothing
beside work — keeps its constraint. R1 decides only among the moves those constraints leave.

**Measured, and said.** Each room line names the moves chosen and their estimated cost: "parked
bge-m3 (~0.4 s to bring back), paged medcpt-query (~0.4 s); the 35B kept (39.7 s)". Each later use
of a moved model records its real cost in the trace, which feeds the table.

**The speech file.** Under R1 the STT's own physical commit still cannot page anyone out (§12.6),
so its room comes only from parks and unloads. §13's choice A (drop its `park: true`) is the one
that lets R1 page for it. München called the same choice "B" in its message to the operator.

Tests (when built): R1 picks the cheaper of park and page per model; it never unloads while a
park or page covers the need; it unloads the 35B only when nothing else can give the room; a
parkable load is never given a page.


**14.1 The known future (operator, 2026-12-20 ~17:20Z, relayed by München, verbatim):** "Louise
knows what comes next. For instance, I know already which collection have been selected. So
basically which embedders will be used to process my query. And then when I decide what to park,
what to page, what to unload, I already know what's likely to come next. So if I have to unload
something, of course I will unload an embedder that I know already will not be used for my query."
- `use(m)` in R1 takes the known future first:
  - a model the live question will use (its selected collections' query encoders and reranker,
    the chat model, the translation model under Quality, the voice) costs its full bring-back,
    ordered by how soon it is needed (the chain's `next_use`, Bélády);
  - a model no live question will use costs its bring-back × the decay of its idle time;
  - so an encoder of an unselected collection goes before anything the chain still needs.
- This extends `question_chain.next_use`, which already orders a chain's own models, to every
  model on the card, through the selected collections.

**14.2 MADLAD over the card in query mode (the operator's answer to §4 B2's open question):** "The
real question is, do I have system memory to page or park it? Because if I do, then the answer is
definitely yes, because at some point I will use MATLAB [MADLAD] in query mode."
- This is already the keeper's rule: `resident.OVER_THE_CARD_IN_QUERY_MODE`, loaded only by paging
  (`page_only`) and never past the host floor, so "where it cannot page it stays unloaded until it
  can". It is kept as is. Under R1 it may also be PARKED where its run is admitted.
- The 12-17 unload of the 35B was not this path (§10.1).

## 15. The architecture's assessment of the seven rules (asked by the operator, 2026-12-20 ~17:30Z)

| # | Rule | Holds? | Amendment proposed | Pros | Cons |
|---|---|---|---|---|---|
| 1 | Mic on: VAD + STT load at once, any mode | Yes | State that in embed mode it overrides 12-17's "the embedders have the priority" for these two models only. Under R1 the embedders are parked or paged, not stopped. | Ends an ambiguity between two operator rules | An embed batch may slow for ~1 s while its encoder is paged |
| 2 | Query mode: the question first | Yes | None beyond the pending reranker wait (default 3 s) | — | — |
| 3 | No CPU unless the file says so | Yes, for whole models | For ops inside a card run: "exactly the measured set", not zero (N2). The token table stays on the host by design. | A rule that can be enforced | ~30 models to measure once |
| 4 | R1: cheapest to bring back; park/page before unload; 35B last | Yes | **Bound paging over the card in query mode too.** Today query mode's only bound is the host floor (11-25). The 12-20 copy-engine hang was paging on a full card (§1b). Embed mode is bounded at 3 GiB over, as measured; query mode should get a measured bound as well. | Removes the hang family that stopped the card today | More parks and unloads when the card is very full; one measurement to set the bound |
| 5 | Lookahead: what the live question will not use goes first | Yes | None. It is Bélády's rule on a known future; after an answer the next question is unknown, and the chain's first model (the voice, or chat) is what is kept. | — | — |
| 6 | Clean switch, no useless idle | Yes | Make "clean" checkable: S1, the System page says "switched cleanly" or names what is left | Verified, not assumed | One check per switch |
| 7 | MADLAD over a full card if the host can page or park it | Yes, conditionally | Same as 4: within the measured bound over the card. MADLAD is the model whose paging copy hung on 12-20. | Keeps its preload where it is safe | Where the bound is reached, MADLAD loads at its first Quality question, as before 12-08 |

**One conflict across the rules:** a `park: true` model's load cannot page others (§12.6). Rules 1
and 4 together therefore ask for the speech model's park to be dropped (§13 choice A).

## 16. R1 generalised: "needed soon", then the cheapest to bring back (operator, 2026-12-20 ~17:45Z, relayed by München, verbatim)

"Allora, diciamo che questa è una regola più generale, cioè in query mode a me serve comunque il
modello di chat, è imprescindibile, per cui diciamo che i modelli che in quella modalità sono
obbligatori o che comunque saranno usati a breve, quelli da scaricare vanno in ordine di costo,
cioè più grosso è il modello che comunque dovrò ricaricare a breve e diciamo più bassa è la
priorità di scaricamento, cioè lo scarico per ultimo il più grosso, se devo. Quindi nel caso del
query mode, per esempio, la chat è obbligatoria, so che la riuserò, quindi diciamo rientra in
questa categoria. In embed mode sarà l'embedder più grosso che so che dovrò usare, ma in embed
mode come faccio a sapere che lo devo usare? Lo so perché le collezioni che lo usano sono in embed
full e soprattutto hanno roba da embeddare, cioè una collezione full che comunque non ha niente
da embeddare in quel momento, il suo embedder io lo posso anche scaricare dalla memoria se
proprio serve. Questo diciamo per esprimere il concetto di so che quel modello che sto valutando di
scaricare dovrò ricaricarlo a breve e quindi cerco di scaricare solo quello che mi costa per
primo, quello che mi costa di meno."

**The 35B is no longer a special case.** It falls last by its own cost. R1 now reads:

1. **NEEDED SOON**, by mode and by the known future:
   - query mode: the chat model, always. In addition, the live question's encoders, reranker,
     translation and voice (§14.1).
   - embed mode: the encoder of every collection with `embed = full` that HAS work pending, read
     from the worker's own per-collection embed backlog. A full collection with nothing to embed
     does not make its encoder needed.
   - any mode: the VAD and STT while the microphone is open (rule 1).
2. **Moves before unloads:** park or page, whichever is cheaper per model, always before any
   unload. This is unchanged, within its constraints (the host floor, nothing beside work, the
   bound over the card that §15 proposes, never a page for a parkable commit).
3. **Unloads:**
   - first, models NOT needed soon. Among them, GreedyDual-Size by idle time and cost, so the
     oldest and cheapest go first;
   - then, only if still short, models needed soon, in INCREASING bring-back cost: the cheapest
     to reload first, the biggest last. In query mode that puts the 35B last; in embed mode, the
     biggest encoder with work pending.

- *Pro:* one rule with no names in it. A model chosen later as chat, or a new big encoder, gets the
  same treatment.
- *Con:* "needed soon" in embed mode depends on the backlog reading being current. A collection
  whose backlog is read as empty while its next batch is being scanned could lose its encoder.
  That reload is the cost of an unload the rule could not see coming; the backlog read is the
  worker's own, so it is as current as the worker's scheduling.

The tests R1 owes add these cases:
- query mode: the chat model is unloaded last among needed-soon models, because of its cost;
- embed mode: the encoder of a full collection with no backlog goes before one with a backlog;
- needed-soon models are unloaded cheapest first.

## 17. What the driver does with a paged buffer (xe + TTM, kernel v6.18 source; read, not yet measured)

The operator's question (2026-12-20 ~17:55Z): what does "the driver brings it back, else reads from host RAM" mean, and why not always swap two pieces?

1. **Eviction.** When the card is full, TTM evicts an idle buffer object (BO, ≤2 GiB in our engine) from VRAM to `XE_PL_TT` (`xe_evict_flags`: VRAM → `tt_placement`): host RAM mapped to the card over PCIe (GTT). The VM's preempt fence suspends that process's queues.
2. **Rebind** (`preempt_rebind_work_func` → `xe_vm_validate_rebind`) runs before the queues resume, never on access (no page faults here). Each evicted BO is validated with `allow_res_evict = false`.
3. **`ttm_bo_validate`, two passes.** Pass 1 (`force_space = false`): VRAM (the desired place) is tried WITHOUT evicting anyone; if free VRAM is there, the BO comes back. If not (ENOSPC), pass 2 (`force_space = true`) first asks `ttm_resource_compatible(…, evicting = true)`, which skips the desired place and accepts the fallback: a BO already in TT is "compatible", and validate returns 0. **It stays in TT, bound, and the card reads it over PCIe.**
4. So the answer to "it could swap two pages, that should always be possible": **the driver never swaps to bring a buffer back.** It takes VRAM only if VRAM is free at that moment; it evicts others only to place a BO that has no compatible place at all, not to promote one sitting in its fallback. Nothing later retries: the BO stays in GTT until it is evicted again or freed. Freeing VRAM afterwards (an unload, a park) does not pull it back. This matches München's GTT-after-answer readings (§12.5).
5. **Userspace control.** v6.18 has VM madvise with a `preferred_loc` attribute, but it applies to the system-allocator (SVM, CPU-address-mirror) ranges, not to BO-backed allocations such as our weights. No placement flag, no prefetch, and no debugfs knob promotes a BO. Not checked: which flags compute-runtime passes for a Level Zero device allocation on BMG. The fallback seen live shows TT is among them.

**What follows for Louise (R1, §14/§16).** The choice "read from host or page something else out" is never the driver's; it can only be Louise's, by its own moves:
- a paged MoE model (35B) costs nothing to leave in GTT (1,376 vs 2,970 ms, §12.5); leave it;
- a paged DENSE model is read 5–10× slower until it is reloaded. Once VRAM is free, the way back is a reload or, for a parkable model, a park and un-park (a copy at 16.2 GiB/s);
- R1's cost table gains one term per dense model: the expected uses before the next eviction × its GTT slowdown, set against the reload cost. A dense model that will be used soon is brought back by a park round trip when room exists. Until that is measured, the existing rule stands.

Standardised alternative: `DRM_XE_VM_MADVISE` preferred-location for BOs, if upstream extends it. Adopting it would take an engine patch plus a kernel that has it; it would pay once it promotes on rebind.

## 18. What the future holds, and the other vendors (operator via München, 2026-12-20 ~18:15Z)

Sources are read where marked **src**. The rest are web reports gathered by a helper, unverified.

**xe, beyond 6.18.**
- **src v7.4-rc7:** `ttm_resource_compatible` and `ttm_bo_validate` are unchanged. A BO in its fallback is still never promoted by evicting others. madvise `preferred_loc` still skips BO VMAs (`/*TODO: Extend attributes to bo based vmas */`, xe_vm_madvise.c).
- **src:** `DRM_XE_VM_BIND_OP_PREFETCH` on a BO VMA calls `xe_bo_migrate(bo, VRAM)` with a single place and no fallback, so it MAY evict others. That is the "swap", and userspace can ask for it today.
- **Web:** no series extends preferred_loc to BOs, or promotes on rebind. A July 2026 reviewer said it "needs a design call first". Purgeable-BO madvise is merged (7.1). A BO-prefetch fix to CONSULT_MEM_ADVISE_PREF_LOC was merged mid-2026.

**compute-runtime, src at 7c5c11f (2026-12-20).**
- `zeCommandListAppendMemoryPrefetch` reaches `setVmPrefetch` (the bind prefetch) only for SHARED USM allocations, and only when `hasKmdMigrationSupport()`. That is off unless the debug key `UseKmdMigration=1`.
- Device allocations, which hold our weights, are never prefetched.
- Web: issue #1047 (B70 device allocations accepted beyond VRAM) is open and unanswered. Deferred backing (`EnableDeferBacking`) is described in #968.

**This node.** TrueNAS 27.0.1 (15 Dec 2026) ships 6.18.67, as the node runs now. TrueNAS releases once a year, and no date is announced for the next. A newer xe will not reach this node in 2027 unless TrueNAS changes kernel within 27.x.

**AMD (amdgpu/KFD).**
- **src v7.4-rc7:** a KFD VRAM allocation (`hipMalloc`) is REFUSED with ENOMEM beyond the device's available VRAM, accounted over every KFD process (`amdgpu_amdkfd_reserve_mem_limit`). So compute processes never overcommit one another, unlike xe.
- **src:** evictions happen anyway (graphics, TTM). The restore worker then validates to VRAM ONLY, which may evict others: the swap. If that fails, the BO falls back to GTT until the next restore.
- Managed memory has `hipMemPrefetchAsync`/`hipMemAdvise`. Fault-driven migration needs XNACK, which consumer RDNA cards do not offer (not verified for the RX 9060 XT).

**NVIDIA.** I cannot read the closed driver; this is from its documentation, as München stated it. `cudaMalloc` is never oversubscribed, so a full card gives OOM. Paging, prefetch and preferred location exist only for managed memory.

**llama.cpp.**
- CUDA and HIP use `cudaMalloc`/`hipMalloc`, unless `GGML_CUDA_ENABLE_UNIFIED_MEMORY=1` (managed memory).
- SYCL uses device allocations, so on xe the weights can be paged and are never prefetched.

**So: on NVIDIA and AMD a full card refuses the load.** Louise must already make room (park, page-free move, unload) before loading there. The B70's silent overcommit is the exception, not the rule.

| Path | Pros | Cons |
|---|---|---|
| **A. Louise-side re-homing, vendor-neutral** (free VRAM, then park/un-park or reload a dense model found in GTT; read GTT residency from fdinfo) | Works on every vendor and kernel; the same R1 cost table; Louise already owns park/unload; needs no driver or kernel change | A reload costs seconds; needs fdinfo per vendor to see where a model sits; xe-only benefit today |
| B. Engine patch: weights as shared USM + `UseKmdMigration=1` + prefetch (xe) | Uses the driver's own swap (bind prefetch), per buffer, no reload | Debug-key path, unsupported for production; shared USM may change kernel speed and invariant-12 bytes; xe only; must be measured |
| C. Wait for upstream | No work | Nothing is pending; this node's kernel is fixed through 2027 |
| D. Status quo (leave dense models in GTT) | No work | Dense models stay 5–10× slower until something evicts them again |

**Recommendation: A, vendor-neutral.** Louise has no vendor in config, API or run identity, and must not gain one here. The only vendor-specific piece is how residency is READ (DRM fdinfo `drm-resident-vram0`/`drm-total-gtt`, which is a kernel standard for xe and amdgpu, and NVML for NVIDIA). That reading is behind one function. B stays a measured experiment, never a default.

## 19. Shared USM on the B70 (operator via München, ~18:25Z)

Source: compute-runtime at 7c5c11f (2026-12-20) and llama.cpp master `ggml-sycl.cpp`, both read. The compute-runtime in our LocalAI image was not checked against these lines.

1. **What a shared allocation is on BMG, by default.** It is not migrated by xe on a GPU fault. Without `UseKmdMigration` (a debug key, default off), a shared allocation on a card with local memory has DUAL storage (`createUnifiedAllocationWithDeviceStorage`): a CPU copy plus an ordinary device BO. The runtime's own page-fault manager (SIGSEGV on CPU access) copies between the two at kernel launch. The GPU reads the device BO, and xe evicts that BO to GTT exactly as it evicts device memory today. Nothing is gained against the swap problem. The host holds a second copy of every weight.
2. **An application prefetch does nothing.** `zeCommandListAppendMemoryPrefetch` on a shared allocation (what `sycl::queue::prefetch` calls) returns SUCCESS and does nothing unless the debug key `AppendMemoryPrefetchForKmdMigratedSharedAllocations` is set. The driver's swap (bind PREFETCH → `xe_bo_migrate`) is reached only with KMD migration ON, which is a second debug key. Not settled: whether GPU faults then migrate on this kernel (recoverable-fault VMs).
3. **llama.cpp SYCL has no counterpart of `GGML_CUDA_ENABLE_UNIFIED_MEMORY`.** Every buffer is `malloc_device`. Shared weights would be an engine patch of ours on the allocator, beside parkable 0015.

**Verdict: not viable as production.**
- By default it changes nothing for paging, and doubles host memory.
- The path that does reach the driver's swap takes two debug keys that Intel documents as debug, plus an engine patch.
- Its speed and its bytes (invariant 12, XMX/oneDNN kernels on KMD-migrated memory) are unmeasured.

A test on a copy would settle only the debug path. §18's choice A stands.

## 20. The operator's decision on unified memory, and the re-check for December 2027

The operator, 2026-12-20, relayed by München (verbatim, Italian): "È un test inutile, almeno adesso abbiamo una panoramica. Va bene, registra queste informazioni così che nel futuro possiamo controllare gli aggiornamenti del software per vedere che cosa sarà disponibile magari tra un anno. Quindi la strada è fare il parking e riportare il modello in VRAM. Scaricarlo e ricaricarlo è un processo decisamente doloroso, ma chiaramente se non c'è altra alternativa da valutare il momento opportuno per farlo."

**Decided:**
- No shared-USM test.
- The way is §18's A: Louise parks a model, then brings it back into VRAM.
- Unload and reload only when nothing else is possible, at a well-chosen moment. That is R1's cost table (§14/§16) choosing the time, never a reflex.

**Web reports from München for the record, not verified here:**
- compute-runtime #1009: the first shared-USM allocation crashes the process with UseKmdMigration 0 or 1 (page-fault handler).
- compute-runtime #1090: a B70 hang; shared USM untested there.
- chipStar #1110: prefetch on shared allocations gave host-side segfaults.
- llama.cpp #21827: a zero-copy proposal for Lunar Lake, no more.
- xe in Linux 7.4: CPU binds and ULLS on the migration queue make page faults several GB/s faster on Battlemage (Phoronix only; power not measured).
- No public test of shared USM with migration on Battlemage was found.

**Re-check, about December 2027.** Each line names what would change the decision.

| Check | Where | Would change |
|---|---|---|
| TrueNAS ships a kernel ≥ 7.4 | TrueNAS version notes | The faster fault path reaches the node |
| xe madvise `preferred_loc` covers BO VMAs (the TODO in xe_vm_madvise.c is gone) | `drivers/gpu/drm/xe/xe_vm_madvise.c` | A placement hint for our weights |
| TTM/xe promote a BO out of its fallback on rebind | `ttm_resource_compatible`, `ttm_bo_validate`, `xe_vm_validate_rebind` | The driver swaps by itself; re-homing becomes unnecessary on xe |
| compute-runtime migrates by KMD on BMG by default (`hasKmdMigrationSupport` no longer a debug key), and prefetch of shared allocations is not behind `AppendMemoryPrefetchForKmdMigratedSharedAllocations` | `drm_neo.cpp`, `cmdlist_hw.inl` | An application prefetch reaches the driver's swap |
| compute-runtime #1009 and #1090 closed | GitHub issues | Shared USM is safe to try |
| llama.cpp SYCL offers a unified/shared-memory option | `ggml-sycl.cpp` (`malloc_shared`) | No engine patch of ours needed |
| AMD: restore still promotes to VRAM by eviction; KFD still refuses VRAM overcommit | `amdgpu_amdkfd_gpuvm.c` | Re-homing's need on AMD |

If enough of these have changed, a test on a copy is the next step, on the operator's word.

**Decided** (operator, 2026-12-20, typed in München's session: "2. Keep it"): the speech model stays `park: true`. No YAML change and no new run.
