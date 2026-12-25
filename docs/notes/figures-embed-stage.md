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

## 2. The choice: two boxes in the grow profile, under the embed mode

The operator's answer to Q1 (relayed by München, 2026-12-24, verbatim; it replaced an "A" he had
given first): "Embedding mode rules any kind of embedding. Embedding of text and images must be
different check boxes in the grow profile page."

- **The mode rules every kind.** `embed = "off"` embeds nothing: no text, no image, no description.
  The 12-18 rule (`db.model_work_off`) stands unchanged.
- **While the mode embeds, two keys in the collection file decide** (desired state, invariant 10;
  `collection_file.SETTABLE`):
  - `embed_text = true | false`;
  - `embed_figures = true | false`, only on a space with `space.figures` (refused elsewhere, at
    load and at `--set`).
  - Not stated means checked, so no held collection changes at the deploy.
- **The resolutions.** `collections.text_embed_of` and `collections.figures_embed_of`. They are read
  by the text stage (`worker._producer_step`, `_stream_may_go_on`), by the figures keeper and the
  command (`figure_embed.figures_work_off`: the mode first, then the box, read from the file as it is
  now), and by the card (`collection_card._embed_kinds_view`).
- **The grow profile.** Every grow dialog ends with an "embed what" group: a Text box and, where
  the space has figures, an Images box. It posts `POST /admin/library/{name}/embed-kinds`, which
  writes the file through its one writer.
  - RULE 2: two boxes and nothing else; the model, the run and the gate are the system's.
  - The Met can embed its images only: mode on, Text unchecked, Images checked.
- **Text unchecked.** The text stage offers no document to the encoder and marks none (an idle).
  Checked again, it goes on where it stood.

## 3. The stage: one keeper, `figures-keeper`, one collection at a time

What runs is the operator's command, unchanged: `louise hold figures embed <name>`, in a process of
its own, through `update.run_child` (the update keeper's child runner, which now takes the
command and the label). The command keeps its gate per answer, its faults, its moves, its commit
every 256 and its lease (FIGURES_LOCK), so a hand pass and the keeper exclude each other. The keeper
(app/node/worker_figures.py) decides only when the command runs (CLAUDE.md "wrap, do not rewrite").

**One at a time.** The figure load answers one image a request (`parallel: 1`, D8), so two passes
would only queue on it. One node-life thread is started with the worker. The round offers it the
collections it runs that have a figures side.

**When: the cost rule.** A pass walks every part of the latest snapshot, so the keeper starts one
only where `figure_embed.due` says the latest snapshot is not the one the last whole pass embedded.
- That is the `passed` key of `state/figure-progress.json`. Only a whole, uninterrupted, non-dry
  pass writes it (`cmd_figures_embed`).
- A collection whose images are all embedded costs a listing of its snapshots' names and one small
  file a beat (FIGURES_BEAT_S, default 600 s). This is held by a cost test.
- After a deploy the first pass over each collection skips every held figure. The only cost is its
  walk of the parts.

**The part cursor** (operator, 2026-12-24, relayed: "Implement a cursor: avoid repetitive
operations if the cost is small (i.e. implementing a cursor), anyway a rescan can be manually
triggered"). `state/figure-cursor.json` names each part a pass finished. A later pass does not read
a part again while three things are unchanged, each judged by content:
- the part: its snapshot entry's `records_root` and `root`;
- the rule: the space's figure input rule and its figures side's calibration;
- the table: an AdHash of every `(id, figure, source)` it holds (Bellare & Micciancio 1997, kept
  incrementally as the pass writes).

Anything else that touched the table (a carry, a re-creation, a hand) discards the whole cursor.
A part is entered only after its rows are committed, and only when none of its figures is to be
asked again (a kept missing-container fault is asked again). `hold figures embed <name> --rescan`
reads every part and writes the cursor anew; it is a command for operators (RULE 2), not in the
Library. A pass stopped midway resumes at its first unfinished part, and a new snapshot reads only
its changed parts.

Found while building it: a part's stale rows were sought by a walk of the WHOLE held table, once
per part (a per-part cost of the corpus' size). They are now sought among the part's own books'
ids (`HeldDigest.of_books`).

**What stops it.** Asked before a pass and at every poll of the child (1 s):
- the worker's stop;
- `node_state.runs(state, EMBED)` (query mode stands down, as text does);
- the collection paused;
- the licence;
- the mode, then the Images box;
- the collection no longer offered (locked, retired, its file gone).

The child then ends its request in flight, writes what was answered and exits 130. The worker's
stop joins the keeper.

**Exits.**
- 0: done.
- 3 (deferred: the encoder busy or unreachable): asked again after FIGURES_DEFER_S (300 s).
- 2 (a rule: a run not validated, the licence): asked again after FIGURES_RULE_RECHECK_S (3,600 s).
- A memory kill (a SIGKILL the keeper did not send, or the cgroup's `oom_kill` risen): held
  (`figure_embed.MEMORY_HOLD`). The keeper, `hold figures embed` and supervise-pass.sh all refuse it
  until `deploy/release-oom.sh <name> --cause|--diagnostic TEXT` releases it, logged to
  `state/oom-holds.log` (CLAUDE.md, "An OOM kill is not relaunched until its cause is known").

**Memory.** The child is admitted in the worker's budget at its largest measured peak, else
FIGURES_CHILD_GUESS_GIB (2 GiB), and counted as it grows (`parallel.Tracked`), as the update
keeper's child is.

**Every timing is configurable** (FIGURES_KEEPER, FIGURES_BEAT_S, FIGURES_DEFER_S,
FIGURES_RULE_RECHECK_S, FIGURES_STOP_GRACE_S, FIGURES_CHILD_GUESS_GIB, FIGURES_ROOM_WAIT_S;
app/store/config.py).

**Standardised alternative, not taken.** A job scheduler (systemd timers, Celery beat) would run the
pass. The worker already has one keeper of this shape and its child runner, so a second one costs
less than a new system. Revisit at a third.

**The stage table.** A `figures-keeper` runner row in app/stages.toml (`clear`: the child), and a row
in scheduling.md §1.

## 4. What stays

- `hold figures embed` stays for operators: the same pass under the same lease.
- `supervise-pass.sh` runs are no longer needed for the Met and the Louvre once the keeper is live.

## 5. scheduling.md §6

1. The worker log as a time series: the hand pass München started today (Louvre, then Met).
2. Numbers asked of München from that pass, as BEFORE:
   - figures/s on the card;
   - the time from the pass's start to its first request (the walk: decides the part cursor);
   - the CPU per figure;
   - text tok/s with the pass beside it, against without.
3. Queries: none new on a manifest; the keeper reads a directory listing and a file.
4. One layer down: the step-sisters' read pass is synced every round (`_sync_model_pass`) and has no
   such gap. Checked, not changed.
5. Every wait is bounded: the child's poll (1 s), the stop's grace (FIGURES_STOP_GRACE_S), the
   room (FIGURES_ROOM_WAIT_S), the beat.
6. Finished, empty, errored:
   - a collection at target costs one listing and one file;
   - no snapshot: nothing;
   - no figures side: not offered;
   - deferred or refused: asked again later;
   - a memory kill: held.
7. The cost test: tests/test_worker_figures.py, `test_a_collection_whose_images_are_embedded_costs_
   one_listing_and_one_small_file`.
8. One deploy, verified with the code's own path:
   - the keeper's "figures pass (…)" and "exit 0" lines in the worker log;
   - the card's figures done count moving while text embeds beside it.
9. A scheduling-log.md row: BEFORE from the hand pass (2), AFTER from the keeper's first passes.
10. Each kind and entry, by test or on the node:
    - Met, Louvre (a figures side), Gutenberg (figures in its records);
    - a collection with no figures side;
    - entered fresh, after a deploy, after the node's pause, after its own box off and on;
    - a newer snapshot.

## 6. Q1, answered

The operator's answer, 2026-12-24, as §2 states it: the mode rules every kind, and the two boxes
each decide their own kind. The table put to him (A: each box alone; B: images only under text) is
superseded by his answer, which is neither: the text has a box of its own too.

## 7. The Louvre's numbers (München's question)

- **~520k** counts OBJECTS: what the Louvre's sitemap lists (louvre.md, `acquire/louvre.py`).
  figure-embeddings.md §1 labels it "admitted pictures ~520k", which is wrong. The demo's 710 notices
  gave 1,329 pictures and 1,326 thumbnails, about 1.9 pictures an object.
- **36,635** is the pass's target: the carried figures, thumbnails excluded (the originals-only rule,
  `renditions`), in the records of the latest snapshot. It grows as fetch and records advance toward
  the ~520k objects. Both numbers are right; they count different things. The §1 label is corrected
  in this branch.
