# The collection template — one for every collection

*Architecture, 2026-12-11. The operator, verbatim: "You design the template
of every collection. The dedicated session adapts the template to the
specific source, but the final architectural choice is yours." Said after
the Louvre's pictures cost a day and seven defects in a second path built
beside the Met's (#1324–#1328, replaced by the operator's "A").*

## 1. Who decides what

- **Architecture owns the template**: the layers below, and the code that
  implements each one.
- **A dedicated session adapts it** to its source. What it adapts:
  - the spec: endpoints, etiquette, profiles, labels;
  - the listing;
  - what a unit holds;
  - the parser's mapping to 09 §9.5 and `extra`;
  - the terms and the admitted rules;
  - the slices;
  - the sizes it MEASURED.
- **A session never adds a mechanism the template lacks.** This covers a
  storage, a fetch loop, a ledger, a worker thread or slice, a branch in a
  shared reader (`figures_of`, the read stage, `holdings`, the seeder), and
  a format field. It asks Architecture instead. Architecture either extends
  the template for every collection, in the shared code, once, or refuses.
- **Every new collection's design note opens with "Template departures"**:
  none, or each departure with Architecture's decision. Architecture
  reviews that note before any code, then every PR against the template.

## 2. The layers, and the code that is the template

| # | Layer | The template (reuse it; change it there, for all) |
|---|---|---|
| 1 | Acquisition | An `AcquisitionSpec` (app/acquire/specs.py) on the engine. Inventory and `unit_fetcher`: one unit per entity, holding the origin's files for it, its own files (images included) first and the unit's completion mark last, resumable. Etiquette is FOUND (app/acquire/aimd.py); a refusal is a deferral with a cool-down. Every byte goes under the budget (invariant 5). Profiles carry labels and MEASURED `estimated_bytes`. Licence class and TERMS per invariant 9. Where a bulk exists, the bulk comes first. Reference: `MET_SPEC`, app/acquire/met.py. |
| 2 | Origin form | The source module states "THE ORIGIN FORM, and why" (invariant 11; tests/test_invariant_11_origin_form.py). |
| 3 | Records | app/plugins/<name>/source.py: one record per entity, `record_line`, every field (§9.5 plus `extra`), `origin_hash` over the unit's own bytes. Origin gaps go through app/rage/degraded.py. Reference: app/plugins/met/source.py. |
| 4 | Figures | Named in the record by sha256, `carried: true`. A picture the unit does not hold has NO entry: its `seq` is left free and `origin_gaps` says why — `absent` (the origin did not give it) or `not-admitted` (the collection's written rule forbids holding it) — read from the unit's RAGE mark (app/rage/degraded.py: `lacks`, `withheld`). No new collection writes `carried: false` (09 §9.5: kept for records already published). Held in the unit and built into containers by the records build (app/hold/figures.py, app/pack/plate_cache.py), with `renditions` and `read_slices`. One display path: app/ask/figures.py. Previews are views under `LOUISE_CACHE_DIR`. |
| 5 | Travel | Codex `privacy`, `publication` and the licence. `license.origin_only: ["figures"]` (decided by RAGE, app/rage/origin_only.py): held exactly like any figure; its containers are never published, seeded or served. |
| 6 | Space | `hold collection new` (docs/notes/new-collection.md), never commands chained by hand. |
| 7 | Derived work | A step-sister (app/hold/step_create.py, the read stage) or an annotations collection. Never written into the source. |
| 8 | States | Ready, lazy, shelved and boxed through app/hold/shelf.py: nothing per collection. |
| 9 | Updates | docs/notes/collection-updates.md; for a legal collection, the bulk at most once a day. |
| 10 | Checks | tests/pack/test_origin_fidelity.py, `records-vs-origin`, and the test pool of docs/notes/legal-collection-template.md §12. |

## 3. References by kind

- **Pictures with records** (museums, archives of images): the Met,
  docs/notes/image-collections.md and app/plugins/met.
  - The Louvre adapts it: its admitted pictures ride in its units, and the
    mark keeps them from travelling (docs/notes/origin-only-content.md).
- **Law:** docs/notes/legal-collection-template.md (Normattiva's template)
  and its checklist §11.
- **Any other kind:** the design note names the held collection nearest to
  it and follows that one. A layer that collection lacks is a question for
  Architecture (§1).
