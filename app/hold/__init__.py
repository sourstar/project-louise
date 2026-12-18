"""Hold — everything about keeping your own copy complete, current and
checked, with no other peer involved. docs/07-commands.md §7.1.

One module per noun of the command tree (07 §7.4 lists them), and three
kinds of code, which `app/layout.toml` puts in three layers (07 §7.4,
amended 2026-12-18):

- the FORMAT — the Codex and its ids and the bytes 09 fixes (`codex`,
  `bundle`, `envelope`, `vectors`, `figures`, …). A script that computes a
  Codex id must not need a database, an encoder or a network: these
  modules import nothing above the format;
- RAGE's MODEL WORK (`embedder`, `runs`, `gate_answers`, `calibrate`,
  `describer`, `read_stage`, …), which docs/notes/rage.md §4 moves into
  `app/rage` when its code is next changed;
- CUSTODY — the verbs, each a resumable change to one collection.

Nothing is imported here: each module is imported by name."""
