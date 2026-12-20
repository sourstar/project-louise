"""WHAT SISTERS SHARE, ONE TABLE (operator, 2026-12-20, non-negotiable:
"le sorelle condividono tutto il materiale che possono condividere, e se ci
sono lavori in corso da fare, questo viene fatto una sola volta"; 02 §2.7;
docs/notes/sisters-share-the-work.md).

Every stage, maintainer pass and per-collection job of the worker that runs
over a corpus a sister may also hold is named here, with one of:

- `SHARED`: done once on the node; the other sisters take it (where:
  the function that takes it);
- `OWN`: her own by rule, made from what is shared and never recomputed from
  the corpus — keyed on her rowids, her space, her own rules (why);
- `TWICE`: still done by each sister. A defect: the test
  (tests/test_sisters_share_the_work.py) fails while any entry is TWICE.

A new stage or pass that is not in this table fails the same test: whoever
adds it says here which of the three it is.
"""
from __future__ import annotations

SHARED, OWN, TWICE = "shared", "own", "twice"

#: name -> (status, where it is shared / why it is her own / what fixes it)
WORK: dict[str, tuple[str, str]] = {
    # -- the worker's stages (app/node/worker.py STAGES) --------------------
    "rdf": (SHARED, "app/node/worker_rdf.py copy_round; app/hold/parse_share.py (the parse key, "
                    "with or without a shared index; validity statements with the parse)"),
    "fts": (SHARED, "app/node/worker.py _fts_copy_round; app/hold/text_index.py copy_marks"),
    "embed": (OWN, "her vectors, in her own space (02 §2.4)"),
    # -- what the stages and jobs around them do ------------------------------
    "acquire": (SHARED, "app/hold/recreate.py share_origin; app/engines/collections.py _one_acquirer"),
    "derived": (SHARED, "app/store/derived.py: keyed on the origin's resolved path"),
    "scan": (TWICE, "W1: each sister walks and hashes the same origin"),
    "embed-chunks": (TWICE, "W2: text loaded and chunks cut per sister"),
    "update-run": (SHARED, "app/hold/update.py _records_from; app/hold/parse_share.py update_group "
                           "(the writer builds the run's records once, her sisters take them)"),
    "describe": (SHARED, "app/hold/describer.py carry_across (a reading made once, carried by read_key "
                         "to every step-sister of the same author); app/hold/read_run.py figures_lock "
                         "(one reader per figures folder)"),
    # -- the index maintainer (app/node/worker_maintain.py _maintain_one) ------
    "_maintain_vector_index": (OWN, "her vector table's index, in her own space"),
    "_maintain_catalog": (OWN, "her catalogue, keyed on her own rowids"),
    "_maintain_work_kind": (OWN, "her own rules (app/ask/work_kind.py), from her copied parse"),
    "_rederive_amendments": (TWICE, "W4: validity amendments re-derived per manifest"),
    "_rechain_validity": (TWICE, "W4: validity chains rebuilt per manifest"),
    "roll": (TWICE, "W4: validity's daily roll per manifest"),
    "_maintain_ask_indexes": (TWICE, "W4: facets and edges per snapshot per sister"),
    "_verify_cited": (TWICE, "W4: per manifest"),
    "_refresh_anchor": (TWICE, "W4: per manifest"),
    "_heal_origin_missing": (TWICE, "W4: per manifest"),
}


def twice() -> list[str]:
    """What is still done by each sister: the defects the rule names."""
    return sorted(k for k, (status, _w) in WORK.items() if status == TWICE)
