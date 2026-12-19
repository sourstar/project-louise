# The read stage — a step-sister's read run as a worker stage (DESIGN, for Architecture)

> **2026-12-06: the read gate and R6's "new step-sister on the new describer" are superseded, pending the
> operator's review** ([step-sister-authors-amendment.md](step-sister-authors-amendment.md) §9).

*2026-11-29. APPROVED by Architecture the same day WITH SIX CHANGES, applied
below and marked (R1–R6). The operator, in Architecture's session: "A", the read of
met-described runs as a WORKER STAGE. Architecture's conditions, the same day:
a scheduling change, so docs/notes/scheduling.md §6 first. The 100-image test
measures the cost per figure and the card time, and `louise dev
schedule-report` numbers go in the stage's commit message. Until the stage
exists, the read runs by hand, for the 100-image test only: no cron and no
supervised pass. NOTHING HERE IS BUILT until Architecture has reviewed it and
the numbers exist.*

## AS BUILT (2026-12-06; operator: "Implement The met described step sister")

Built as §9's ONE MODEL PASS (`app/hold/model_pass.py`) with met-described's
read as its first producer (`app/hold/read_stage.py`), wired in the worker
(`_sync_model_pass`). Where the build differs from the design above:

- **One pass thread** (`model-pass`) serves each resource in turn. There is
  one card today. A second card is one thread per resource, the change being
  where `Pass.run` starts.
- **R1's question is the node's cross-process claim**
  (`dispatch.interactive_active`, with its five-minute linger), not
  `sched.reserve()`: questions run in the web process, which the worker's
  scheduler cannot see. It is asked before a turn, between figures and every
  0.1 s while a reading streams. A question closes the stream (llama.cpp stops
  the slot); the figure is not marked and is read again after.
- **The gate is measured STREAMED** (`read_gate` reads its 16 figures as the
  stage does, plus one unstreamed reading held to the same bytes;
  `gate_passed(..., stream=True)`). A gate recorded before this build does not
  open the stage: `louise hold collection read met-described --gate` once.
- **Run modes.** It reads in `running` and `acquire-only` (query mode's run
  mode). It stands down when paused or seed-only, when the node profile holds
  model work, when her licence is not acknowledged, or when her embed mode is
  `off` (operator, 2026-12-18: "Embed off must shut off the description of the
  images as well"): a collection set not to embed loads no describer and
  describes no image. Her embed mode is the embed stage's own resolution
  (`db.get_scope`: the file, or a Library override until the next restart).
- **The mode rule compares weights files** (`parameters.model`) of the
  describer and of each mode's chat model, as LocalAI serves them
  (`/api/models/edit`). Model files are read as JSON, or as YAML for those two
  keys only, so no YAML dependency is added. The standard alternative is
  PyYAML, worth adopting if a model file ever uses YAML beyond those keys.
- **Where the reason goes.** The stage writes `read-progress.json` `why`. The
  completeness gate reads it, so the cascade keeper's `woken.json` says it.
  The stage never writes `woken.json`.
- **R2 as built.** Only figures her source does not hold yet go on the
  waiting list (at most 5,000), each with its container's stamp. A deferral
  skips nothing: the same figure is asked again after a backoff of 60 s,
  doubling to 900 s. Past the bound, the oldest waiting figures are dropped
  and counted, and the pass says it cannot be whole.
- **Never whole while a figure is out.** No pass is whole while a figure is in
  flight, prepared ahead or given back, since it may yet defer.
- **One reader at a time.** The hand command and the stage share a flock on
  `state/read.lock`.
- **R6 ON THE NODE TODAY.** query mode's chat model is Qwen4, and the
  describer has the 3.6-35B's weights. So the stage idles, saying "the
  describer … is not the chat model of any mode", until a mode's chat model
  shares the describer's weights.
- **R6 DECIDED (the operator, 2026-12-06: "Option C").** The describer moves
  to Qwen4's own weights: `louise-describe-qwen4-35b-a3b`
  (deploy/vega/stage/models/), the chat file
  `louise-chat-qwen4-35b-a3b` but for its name, 16,384 of context, vision
  among its uses, greedy decoding with no penalty, and its projector,
  bartowski's `mmproj-Qwen4-35B-A3B-f16.gguf` (899 MB, sha256
  `96366d80…7bbad`, the chat file's Hub commit 33a60f7). Qwen4's vision tower is
  an unmodified Qwen3-VL ViT (patch 0044's converter), head dim 72, so 0040's
  MKL path runs its attention as it runs the 3.6's.
  - **The mode rule passes in query mode**: both files load the same .gguf.
    It passes for the chat file's MTP arm too (same .gguf), not for hc16 (its
    own file).
  - **Both are in `louise-large-chat`**: asking the describer unloads the chat
    model and the reverse. That swap is §7's case (c), measured on the node.
  - **A new step-sister.** Her method pins the describer's load, its model
    file and its label, so every figure is read again under the new method.
    Her label is the weights file the describer loads,
    `Qwen4-35B-A3B-Q4_K_M`, read from the served model file at `create step`.
    It was the constant "Qwen3.6-35B-A3B" in `describe/method.json`, which
    would have titled a Qwen4 step-sister "described by Qwen3.6-35B-A3B": a
    defect, fixed before her creation (app/hold/step_create.py `label_of`).
  - **The 3.6 met-described** defers for ever once the describer changes (the
    load in force is not her method's). RULE 1: re-created under the same
    name, nothing official having been published from her; her forget needs
    the operator's yes with her size.
  - **Untested on the card**: whether Qwen4 reads figures well, and whether
    its readings reproduce themselves. The streamed read gate answers the
    second before any reading is written.
- **OWED.** §7's numbers (the 100-image test) and the scheduling-log AFTER
  row. The stage reads nothing until the streamed gate passes on the node.

## 0. What it is, in one paragraph

One stage per step-sister held here, the READER. It reads her source's
newest snapshot a few figures at a time, between rounds, through the
describer's gate. It reads only when the node's mode keeps the describer
resident, and it stands aside for any question. It walks the snapshot from a
cursor, so a round costs the figures it reads and never the corpus. It keeps
what is built: the read gate, option B's checks, the carry key and the
completeness gate (app/hold/read_run.py, app/hold/describer.py).

## 1. Where it sits (scheduling.md §1)

| runner | owns | must never |
|---|---|---|
| **reader**, one thread per step-sister (`_reader`, nice 0, like an embed producer) | her readings: the cursor, one figure per unit, its commit, `read-progress.json` | load the describer itself (§3), read while a question waits, hold a manifest lock (she writes files, not the manifest), or touch her source's files except to read a figure |

- **The resource.** `describer:<server>/<model>` in `app/engines/sched.py`, a
  resource of its own beside `encoder:<url>`. A question's model work takes
  `reserve()` first (scheduling.md §11, A5).
- **The group.** The describer shares the 35B's weights and its
  `concurrency_groups: [louise-large-chat]` with the chat model (München,
  #1036). LocalAI's group serialises the two on the card.
- **A QUESTION PREEMPTS THE FIGURE IN FLIGHT (R1).** `reserve()` alone only
  stops a figure from STARTING, and a 512-token reading on the 35B runs
  ~10–20 s, which a question arriving mid-figure would wait out. So when a
  question reserves the large chat model, the reader's request is CANCELLED
  (its HTTP stream closed; llama.cpp stops the slot). The figure is not
  marked and is read again later: a reading is idempotent (greedy, the
  same carry key).

## 2. The unit: ONE figure, its mark atomic (R3), two checks a figure (R4)

Architecture asks that SIGTERM be honoured between figures, and that each
figure's reading be committed before it is marked. Today's `read_batch`
writes a batch at its end, after the checks that follow it (option B).

- **The proposal.** The stage reads with batch 1. Per figure:
  1. the served file's sha256 and the load in force are checked;
  2. the figure is read;
  3. both are checked again;
  4. the PNG is written, then the reading (its mark).
- **TWO CHECK CALLS A FIGURE, NOT FOUR (R4).** The check after figure N is
  the check before figure N+1: one `/api/models/edit` and one `/vega/loads`
  per figure, with `/vega/runs` cached by run id. Only the first figure of a
  turn pays a check before.
- **THE MARK IS ATOMIC (R3).** The PNG, then the reading, are each written
  to a temporary file, fsynced and renamed (`describer._write`: write,
  `fsync`, `os.replace`, as built). The reading's rename IS the mark, so a
  SIGKILL mid-write never leaves a half reading that `held` takes as done.
- **CORES AND SLOTS (R5).** While the model reads figure N, a thread
  PREPARES figure N+1: it loads it from its part's container, checks its
  sha256, decodes, resizes and builds the thumbnail and PNG. That is CPU the
  card does not wait for.
- **SIGTERM.** It is checked between figures, and a figure in flight finishes
  (invariant 2). `louise node stop` waits for it.

## 3. When it reads (the node's mode)

The node's mode of use (app/store/node_mode.py: embed | query | custom) says which
chat model is resident.

- **Reads** only when the describer's weights are the resident chat model's:
  query mode, and custom mode if its `[modes]` entry names it.
- **Stands aside** in embed mode. It never asks the describer there, since
  that would load the 35B over the encoders. It releases its turn as idle
  (B3) and says why once, in `woken.json`: "waits for query mode (the
  describer is not resident in embed mode)".
- **Paused.** A node or collection pause (app/store/node_state.py) stops it like
  any stage.
- **A DESCRIBER NO MODE KEEPS RESIDENT (R6).** If `[models] image_to_text`
  names a model that no mode keeps resident, the reader says so ONCE (log
  and `woken.json`: "the describer <name> is not the chat model of any
  mode; no figure is read") and stays idle. It never stalls silently.
- **THE WAKE RULE (operator, 2026-12-15, "A": "Pause both step-sisters now
  and build the 30-minute wake").** This section's premise, that a mode
  "keeps the describer resident", stopped holding when every chat model joined
  one LocalAI concurrency group (app/engines/chat_group.py, 2026-12-14). Waking the
  describer now unloads the chat model a person asks next. On the node,
  2026-12-15 16:48–16:53 CET, the chat model came back after 70.6 s and then
  240.6 s, no figure was read, and a search was cancelled at 150.1 s.
  - A describer NOT loaded (VeGa's 404) is woken only after `WAKE_QUIET_S`
    (30 min) with no question or search anywhere on the node
    (`dispatch.question_quiet_s`). This reads the search rows, which a
    question's end now writes too.
  - Until then the reader says why on her card ("waits: the describer is not
    loaded, and the node's last question ended N min ago…").
  - A describer already loaded is read as before.
  - At a turn's first check, a describer gone since `blocked` is asked about
    without waking it, and the turn defers.
  - Cost kept: the first question after a 30-minute quiet in which the
    describer was woken still waits for the chat model's cold load.
  - Option C (one model for both) removes that cost and was left for later.

## 4. The cursor (scheduling.md rule 1)

`read_run.source_figures` walks every part of the source snapshot. Over the
Met, that is ~262k records and ~517k figures, each needing a stat of a
reading to know it is carried. Walked whole every round, that cost grows
with the corpus.

- **The cursor.** `read-progress.json` gains `cursor`: `{snapshot, part:
  [slice, n], uid}`. Each turn resumes from it and reads at most the
  quantum's figures (the sched floor: the p90 of a figure's measured cost).
- **A carried figure** (the same carry key) costs one file read and no
  model call. It advances the cursor and counts toward a bounded quota per
  turn, so a turn over 10,000 carried figures still ends.
- **The end of the snapshot.**
  - If there were no deferrals and nothing waiting, the pass is complete:
    prune, `complete: true`, and the completeness gate opens.
  - Otherwise the cursor goes back to the start for the deferred and
    waiting figures. Everything else is carried, cheaply.
- **A new source snapshot** resets the cursor (its id is in it).
- **NO REWALK FOR WHAT WAITS (R2).** The cursor does NOT go back to the start:
  for the Met, figures not held yet can wait for days, and rewalking ~517k
  carried figures would be carry-only turns that "did work" and won rounds.
  Instead:
  - a BOUNDED list of the deferred figures' keys (`read-progress.json`
    `deferred`, at most a few thousand; past that the oldest are dropped,
    and the next source snapshot's pass sees them again);
  - on wrap-around, the reader retries only those;
  - when only figures NOT HELD remain, it releases `idle` until the source
    changes (a newer snapshot, or figures landed: the source part's own
    stamp moves), and `woken.json` says so: "waits for N figures her source
    does not hold yet".

## 5. Did work is not progress (rule 6)

- A turn that read nothing — everything carried, or waiting on figures not
  held — releases with `idle=True`. It never wins the round from the stages
  behind it.
- A carry-only turn is cheap but real work: it advances the cursor. Its cost
  is measured, and it is charged its time as any turn is.

## 6. Deferral and failure (rule 8)

- **Defers the turn, never an error on a figure:**
  - the describer, VeGa or the model file moving;
  - a 404 from `/vega/loads` after one wake;
  - a 5xx.
- **A figure's fault** (bytes not its sha256, undecodable) is recorded by
  name and skipped. That is `read-errors.json`, as built.
- **An OOM kill of the worker** while reading follows CLAUDE.md: it is not
  relaunched until the cause is known. The reader's peak (one figure, a
  PNG of at most `max_side`) is to be measured.

## 7. What the 100-image test must give before the code

| number | why |
|---|---|
| seconds per figure (median, p90), at `max_side` 1024 and `max_tokens` 2048 (512 cut two of ten masterpieces mid-sentence, 2026-11-30; a reading cut at the limit is a fault, never written) | the sched floor and the quantum; the days a whole Met pass takes |
| the two check calls' cost per figure | whether batch 1 is cheap enough (§2) |
| the question's first-token latency three ways: idle, the reader running WITHOUT the cancel, and WITH it (R1) | that a question goes first in practice |
| a concurrency sweep, 1 → the model's parallel slots: throughput and question latency for each (R5), and whether each slot count still passes the read gate's byte check | whether more than one slot is worth having, and whether it keeps the bytes |
| the worker's peak RSS while reading | the memory cap |
| the share of figures refused or empty | `unread` volume |
| the read gate's time | how long a new load costs before reading resumes |

## 8. The checklist (scheduling.md §6), as it applies

1. The worker log, as a time series: the reader logs per figure, with
   duration and verdict (read, carried, deferred, fault).
2. The phases: `tools/sched_report.py` gains the reader's rates.
3. Queries: the reader runs no manifest query; it reads files and record
   parts by index.
4. One layer down: `held` and `carry` each read the reading file once. A
   cost test counts the reads per figure.
5. Bounded waits: every HTTP call is bounded (30 s, the reading 600 s), and
   the fallback is a deferral.
6. Finished, empty, errored: a whole pass opens the gate and then idles; a
   source with no figures is complete at once.
7. Cost tests: the reads per figure, and the figures per turn.
8. One change per deploy, verified on the node with the stage's own code
   paths.
9. A `scheduling-log.md` row before and after.
10. Each way in: started, resumed after its pause and after the node's,
    after a SIGTERM mid-figure, after a source snapshot moved, and in embed
    mode.

## 9. Three producers, one stage (Architecture, 2026-11-30)

*Book summaries (`summarize`) are A NOTE ONLY, no implementation planned
(operator, 2026-11-30: "The design note for the whole book summaries stays as
a note, no implementation is planned"). The pass is built for its producers
as a Protocol, so a third joins without a change to the pass, but the code
serves met-described's read and gutenberg-data's methods. The pass's
numbers wait for the 100-image test. gutenberg-data's own flow is still
measured before its whole run (Architecture, 2026-11-30): ten books through
its mention and relation methods, with the gate and the tokens/s. That gives
its p90 unit cost and the days of card time the operator sees; it was never
for the book summaries.*

The operator: "The books' summaries can be a step-sister"
(derived-reading-amendment.md §10). The same model pass now serves THREE
producers on the 35B: met-described's read (`describe`),
gutenberg-summaries (`summarize`), and gutenberg-data's methods (the
annotations methods that ask the chat model). So the stage is built as ONE
MODEL PASS with producers plugged into it, not one stage per step-sister.

- **The resource is the CARD'S GROUP, not a model name.** The describer and
  the chat model are two LocalAI names over one set of weights, serialised
  by `concurrency_groups: [louise-large-chat]` (#1036). A resource per name
  would let two producers believe they each had the card. So it is
  `group:louise-large-chat`, one per concurrency group, in `app/engines/sched.py`.
  A question's chat on that group `reserve()`s it first and cancels the
  unit in flight (R1).
- **A model in NO concurrency group gets a resource of its own,**
  `model:<server>/<name>` (Architecture, reviewing #1079). Otherwise a peer
  whose YAML names no group would run every flow on that model unguarded.
- **Each producer is a FLOW on it**: one per step-sister or annotations
  method, with DRR's equal quanta, each flow's floor its own measured p90
  unit cost (scheduling.md §11). A figure (~10–20 s), a chapter's map call
  and a book's reduce are different units; the measured floor charges each
  its own cost, so none starves another. A flow with nothing to do leaves
  the rotation (B3) and never wins a round (R2's idle rule, per flow).
- **What a producer gives the pass** (a Protocol in `app/hold/model_pass.py`
  when it is built):
  - `model`: the LocalAI name it asks (the describer or the chat model), for
    the mode rule (§3, R6) and its own two checks per unit (R4: the served
    file and the load in force, each for its own name);
  - `next(cursor) -> unit | None`: its own cursor and bounded deferred list
    (§4, R2), never a walk of the corpus;
  - `prepare(unit)`: the CPU part, on the prepare thread (R5);
  - `ask(unit, cancel)`: one model call, cancellable (R1);
  - `commit(unit, answer)`: write tmp, fsync, rename; the rename is the mark
    (R3);
  - `progress()`: what `woken.json` and the completeness gate read.
- **summarize's unit is ONE CHAPTER, not one book.** A book of 120 chapters
  is too long a unit to stop for SIGTERM, or to cancel for a question. Each
  chapter's map summary is committed as its own file (atomic, R3), under
  the book's carry key. The reduce runs once every chapter of the book is
  held, and its rename is the book record's mark. A book under 45,000
  characters is one unit, the reduce alone, as in summarize.py.
- **gutenberg-data's methods** keep their own derive and claims writing
  (app/hold/annotation_methods.py). In the pass they are a producer whose
  unit is one model call of the method, committed where the method already
  commits it. Moving them in is the annotations owner's change, reviewed on
  its own. The pass only gives them the turn.
- **The 100-image test, plus ten books** (§10 of the amendment) give each
  producer's unit cost. §7's numbers are asked of each producer, and the
  question latency is measured with all three flows busy.
