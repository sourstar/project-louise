"""RAGE — the RAG Engine (docs/notes/rage.md; operator, 2026-11-01).

Louise's own engine: the one code path every collection's embedding, and
every question's encoder call, goes through. It chooses what to embed, fills
the requests, shares the card between collections with a person's query
first, admits only answers from validated runs, and measures itself. It runs
no model (invariant 7), and it is not an *engine* in 09 §9.3's sense — that
is always the encoder's; RAGE's settings are `batch` and `concurrency`.

Its parts, as `app.rage` names them (every module of the package is named
here: tests/test_layout.py).

The card and the models:

- `dispatch` — the gate per encoder URL, the levels, the interactive claim;
- `settings` — the settings in effect for a collection on this node: its
  file's, then the recommendation for this card (app/hold/rage_settings.py);
- `keep` — for how long a model that creates its context per request keeps it
  after an answer, per job type, trimmed here (docs/notes/idle-context-brief.md);
- `reference` — the CPU reference, per model: the one resolution every
  caller goes through;
- `card_record` — the per-second record of the card, the gates and the work done;
- `bench` — a collection's row for a window of that record.

The ingestion every collection shares ("what more than one collection does
is built once, and a second copy is a defect", `scan`):

- `origin_client` — one steady, honest HTTP client per origin, and
  `h2_threads`, its HTTP/2 connection shared between threads;
- `scan` — the discovery gate's stamp: a document is fetched and hashed
  only when its origin's own mark of change moved;
- `rows` — the batched row read of a pass that decides per item;
- `gone` — the deletion signal of an origin that publishes whole dated runs;
- `degraded` — a unit its origin cannot give whole, and `ask_again`, the
  manual trigger that asks for what was held back;
- `figures` — what every collection does with the images of its origin;
- `unit_parts` — a unit that is one file and the parts beside it: a held line is
  taken while its file is unchanged by content and each part at its recorded size;
- `origin_only` — content a collection may fetch and hold, never hand to a peer;
- `family` — a collection's sisters and daughters, for what applies to all;
- `fetch_progress`, `read_progress` — the fetch bar of an origin whose
  total is known, and a step-sister's bar against her source's figures.

Named here and living beside the code they call until it next changes
(wrap, do not rewrite): the feed (`worker._embed_producer`,
`worker_embed._embed_parallel`), the fill (`embeddings.Coalescer`,
`embeddings.coalescing`, `embeddings.batch_size`), the admission
(`run_check`, `hold.runs`).

Nothing is imported here: each part is imported by name
(`from app.rage import dispatch`), so importing one never pulls the others
and no import cycle runs through the package.

Until 2026-11-01 "RAGE" named the model pool, VeGa's predecessor
(model-pool.md@c572c3b); `app/rage/` paths in commits before 2026-10-18
are that pool's, deleted with it.
"""
