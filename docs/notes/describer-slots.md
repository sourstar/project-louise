# The describer reads several figures at once (2026-12-14)

The operator, 2026-12-14: "Make the describer read several figures at once".
Until then a step-sister read one figure at a time, `parallel:1`. That was 9 to
24 s a figure, about 34 an hour per sister. At that rate the Met's 186,775
figures take years.

## The amendment (RULE 1: identical bytes are kept, not recomputed)

- **09 §9.3 `step_of.method.config`.** The model file is pinned with its
  `parallel:<n>` read as `parallel:1` (`describer.slots_neutral`). A held
  Codex pinned at one slot stays pinned, byte for byte, when the file runs
  more. Every other byte of the file still moves the pin.
- **The slots belong to the run, not the method.** `parallel:1` is no longer
  a binding setting at `create step`. The binding rule was "`parallel:1`
  unless batch invariance is measured" (derived-reading-amendment.md §9).
  The measurement is the read gate (03 §3.2, "at the producer's own batch and
  slots"), which reads the 16 figures over the run's OWN slots.
  - Before 2026-12-14 the gate took the slot count from the Codex's engine.
    It now takes it from the load in force (`read_run.gate`).
- **Readings are written only from a run whose gate passed at its slots.**
  A new `parallel` value is a new load, so a new `run_id`, so a new gate. If
  a multi-slot run gives back other bytes, its gate fails and nothing is
  read (invariant 12). Upstream bug S1, SYCL multi-slot KQ, was such a
  failure; the engine carries its fix as patch 0005.
- **The stage asks only what was measured.** `ReadProducer.slots` is the
  passing gate's `slots`; before a gate passes it is 1.
  - `model_pass.run_turn` keeps that many asks in flight.
  - It commits them in the order `next` gave them, so the cursor never
    passes an unwritten figure.
  - It checks after each unit (R4).
  - A figure the model is not asked about waits for the asks in flight.
  - A stop lets the asks in flight land (invariant 2).
  - A question cancels them (R1).

## Deploying it (München)

1. In the describer's model file, set `parallel:<n>` and nothing else.
2. Watch the context per slot. llama.cpp shares `context_size` between the
   slots unless its KV cache is unified, and a reading with its correction
   exchange takes up to about 5.3k tokens (1,024 image + prompts + 2,048 text
   + 2,048 answer).
   - With `context_size` 16,384, `parallel:2` gives 8,192 a slot.
   - `parallel:4` needs a unified KV cache or a larger context. A larger
     context is another byte of the file, so it is another pin; ask first.
3. Measure the speed on the card (`docs/notes/measuring.md`): figures per hour
   at 1, 2 and 4 slots, and the card's memory with the describer loaded.
4. The next turn gates the new run at its own slots. The sister's gate is
   adopted as before when the run and file are the same.
5. Keep the slot count that is fastest with the gate passing.
