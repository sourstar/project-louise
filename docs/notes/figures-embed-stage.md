# Figures embedded by the worker, chosen in the grow profile (design, 2026-12-24)

The operator, 2026-12-24, relayed by München verbatim: "also make the image embedding checkable in the
grow profile and embedded via a worker as the text". This note comes before the code (CLAUDE.md;
scheduling.md §6). It closes figure-embeddings.md §6 step 5's "Not yet: the worker's stage".

## 1. Why

- Image embedding is only `hold figures embed` (app/hold/figure_embed.py), an operator pass under
  `deploy/supervise-pass.sh`. Nothing starts it again.
- When met.toml and louvre.toml were set to `embed = "off"` (12-18), the passes stood down
  (`db.model_work_off`) and nobody restarted them. The Louvre stopped at 27,635 of 36,635, the Met at
  20,490 of 186,775.
- Text has a worker stage, a choice on the card, and a resolution the page shows. Images have none of
  the three.

## 2. The choice: `embed_figures` in the collection file

- **The key.** A key of the collection file (desired state, invariant 10): `embed_figures = "on" | "off"`,
  in `collection_file.SETTABLE`.
  - Shown only for a collection whose Codex has `space.figures`; refused on one without it.
  - A Library override, as `embed-mode` has, lasts until the next restart.
- **Its resolution.** One function, `collections.desired_figures_embed(collection)`, which the
  worker, the card and `hold collection show` all read.
  - The explicit key wins.
  - Without the key, the images follow the text choice (on when `embed` is lazy, all or p2p), so no
    held collection changes at deploy.
- **The grow profile.** The dialog's "embed" group (library.html `embedSlicesBlock`) gets one checkbox,
  "Images", beside the text choice. It posts `POST /admin/library/{name}/embed-figures`, which writes the
  file first, as `embed-mode` does.
  - RULE 2: a checkbox and nothing else. The model, the run and the gate are the system's to
    determine.
- **The card.** It shows "images: on/off" from the same resolution, then done against the target,
  as today (`collection_card._figures_view`).

**The decision this needs** (§6, Q1): how the images box meets the 12-18 rule "Embed off must shut off
the description of the images as well" (`db.model_work_off`).

## 3. The stage: one runner per collection, `figures-<name>`

What runs is the existing pass, wrapped (CLAUDE.md "wrap, do not rewrite"): `figure_embed.build`, with
its gate per answer, its faults, its moves and its commit every 256. The runner adds only when it runs.

**Its gates, asked before each pass and between its requests:**
1. `node_state.runs(worker_state, EMBED)`: run mode, network and profile. Query mode stands down, as
   text does.
2. `desired_figures_embed` is on.
3. The licence (`app/licensing.py`).
4. Vector writes are allowed.
5. `run_check.embed_allowed` for the figures role. A figures run not yet validated is gated by the
   runner, in its own thread (minutes), as the command does: never in the round loop.

**The lease.** It takes `FIGURES_LOCK`, the command's own lease, so a hand pass and the stage exclude
each other. Whichever holds it runs; the other says so and waits.

**WHEN a pass runs: the cost rule.** "A per-round cost scales with the work available." A pass walks
every part of the latest snapshot and reads the table's ids once, which is a corpus-sized cost. So it
runs only when there is work:
- **(a)** the latest snapshot is not the one of the last WHOLE pass (snapshot id and hash, in
  `state/figure-progress.json`, written today only after a whole pass); or
- **(b)** the last pass did not finish. It resumes from the part it stopped at: a cursor (snapshot id,
  part index) in the same file, written at each commit; or
- **(c)** the run, the figure load or the faults file changed since that pass.

Otherwise the runner sleeps on an event that is set when a snapshot is created, the choice is
changed or the node's mode changes, or for FIGURES_IDLE_S (configurable, default 600 s), whichever
comes first. An idle collection costs one stat of the progress file.

**The card.** It goes through `encoder_gate.request`, as text does. The figure load is its own
model (`<embed_model>-figures`, `parallel: 1`). Sharing the card between the two loads is the server's
card gate's job and the room order's, as for any two loads. Nothing new is built for it.

**The cores.** Preparation runs on `threads`, the node profile's cores (`cpu_limit`), as today.

**A stop.** The worker's stop event is passed to `build`, which finishes the request in flight,
writes what was answered and returns. The runner ends with the worker (invariant 2).

**Deferral is not failure.**
- An unreachable endpoint or `GateBusy` defers the pass: nothing is written to a figure, and the
  runner asks again after a backoff.
- A figure that does not decode is a fault of that figure, as today.
- A refused gate pauses the collection's figures, with its reason on the card, until the run or the
  figure load changes.

**Telemetry.** The card reads `figure-progress.json` and `fv.count()`. The runner's own lines say
"a pass over snapshot S: N to embed, from part P" and "N embedded in T s (x/s)". It publishes
nothing itself (CLAUDE.md: telemetry is published by someone other than the worker).

**The stage table.** A `[[runner]]` row `figures-{name}` and a `[[unit]]` row (the unit is a
figure's request; the commit every 256) in app/stages.toml, held by tests/test_stage_rules.py.

## 4. What stays

- `hold figures embed` stays, for operators: the same pass under the same lease.
- `supervise-pass.sh` runs are no longer needed for the Met and the Louvre once the stage is live.
- The 12-18 stand-down (`_ModeStop`, 30 s) becomes the runner's gates, asked between requests.

## 5. scheduling.md §6, before any code

1. The worker log as a time series: what the hand pass München started today shows per figure.
2. Numbers to measure on the live hand pass (asked of München):
   - figures/s on the card, Louvre and Met;
   - a pass's fixed cost before its first request: the held ids read, then the walk to the first
     missing figure;
   - the CPU of preparation per figure;
   - the text embed rate with figures running beside it, against without.
3. Queries: none new on the manifest. The cursor and the snapshot test are a file read.
4. One layer down: the step-sisters' read pass has the same "nothing restarts it" shape
   (`worker_models._sync_model_pass` runs it every round, so it has no such gap). Checked, not
   changed.
5. Every wait is bounded: the gate (WAIT_S), the lease (the command's), the idle sleep
   (FIGURES_IDLE_S).
6. Finished, empty, errored:
   - a collection at target sleeps;
   - one with no `space.figures` has no runner;
   - a refused gate pauses with its reason.
7. The cost test: a collection at target, its snapshot unchanged, runs no pass: one stat a wake, no
   part opened, no id read.
8. One deploy, verified with the code's own path. The card's done count moves while text embeds
   beside it.
9. A scheduling-log.md row: BEFORE (the hand pass's rates), AFTER (the stage's).
10. Each kind and entry:
    - Met, Louvre, Gutenberg (figures inside the epub);
    - a collection with no figures side;
    - entered fresh, resumed from the cursor, after the node's pause, after its own off/on;
    - the snapshot frozen, then a new one.

## 6. Questions for the operator

**Q1. The images box and "embed off".** On 12-18 the operator ruled that text "embed off" also shuts
off image description and image embedding (`db.model_work_off`). With a box for images, which of the
two decides image embedding?

| Choice | Effect | Pros | Cons |
|---|---|---|---|
| A. Each box decides its own work: text off stops text only; images off stops image embedding and image description | The Met with text off and images on embeds its images | What the box says is what runs; the Met and the Louvre need no text embedding to get their images | Amends the 12-18 rule (named) |
| B. Images run only while text embed is on and the box is checked | The Met's images need text embed on too | The 12-18 rule unchanged | A checked box that does nothing while text is off; the Met's case today |

Recommended: A. If the operator says nothing, B: the 12-18 rule stands until he changes it.

## 7. The Louvre's numbers (München's question)

- **~520k** counts OBJECTS: what the Louvre's sitemap lists (louvre.md, `acquire/louvre.py`).
  figure-embeddings.md §1 labels it "admitted pictures ~520k", which is wrong. The demo's 710 notices
  gave 1,329 pictures and 1,326 thumbnails, about 1.9 pictures an object.
- **36,635** is the pass's target: the carried figures, thumbnails excluded (the originals-only rule,
  `renditions`), in the records of the latest snapshot. It grows as fetch and records advance toward
  the ~520k objects. Both numbers are right; they count different things. The §1 label is corrected
  in this branch.
