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
    "scan": (SHARED, "app/engines/scan_share.py: one scan of a physical origin folder at a time, "
                     "across processes (`turn`, a flock), the next takes her sister's hash by "
                     "discovery's own gate (`taken`, `discovery._looks`) and the old run's unit's from a "
                     "derived ledger under the same rule (`held_hash`); each walks with her own cursor "
                     "(her refs, her deletions)"),
    "place-index": (SHARED, "app/hold/place_index.py: keyed on the content of the snapshot's parts "
                            "(`key_of`); a sister with the same parts is answered by the same file"),
    "embed-chunks": (SHARED, "app/hold/chunk_text.py take (a document her writer's table holds whole "
                             "for the same record is taken from there, not cut again; its text stays "
                             "there, B2: app/engines/chunk_text.py resolve)"),
    "update-run": (SHARED, "app/hold/update.py _records_from; app/hold/parse_share.py update_group "
                           "(the writer builds the run's records once, her sisters take them)"),
    "describe": (SHARED, "app/hold/describer.py carry_across (a reading made once, carried by read_key "
                         "to every step-sister of the same author); app/hold/read_run.py figures_lock "
                         "(one reader per figures folder)"),
    # -- the index maintainer (app/node/worker_maintain.py _maintain_one) ------
    "_maintain_vector_index": (OWN, "her vector table's index, in her own space"),
    "_maintain_catalog": (OWN, "her catalogue, keyed on her own rowids"),
    "_maintain_work_kind": (OWN, "her own rules (app/ask/work_kind.py), from her copied parse"),
    "_rederive_amendments": (SHARED, "app/hold/maintain_share.py copy_amendments: a sister's rows at "
                                     "AMENDMENTS_VERSION copied for the same record version; a copying "
                                     "sister never re-derives"),
    "_rechain_validity": (OWN, "her chains, from her own version tables: a Work's chain reads its versions, "
                               "the closures and every statement on its keys with their stating versions "
                               "(validity.recompute), so proving a sister's chain hers takes those same reads on "
                               "both manifests; where her held versions differ (her slices, a copy behind "
                               "her writer's) it is not the same. The statements it reads are shared (rdf)"),
    "roll": (OWN, "her `shown` to her day, from her own version tables: the reasons of "
                  "_rechain_validity, for the few Works a day whose version starts"),
    "_maintain_ask_indexes": (SHARED, "edges, range and field-value postings and content hashes by the part's "
                                      "pieces root (app/ask/traverse.py, ranges.py, fieldvalues.py, "
                                      "app/share/possession.py part_records); the manifest's column facets are "
                                      "hers (her rows in scope), the vector validity columns hers (her space)"),
    "_verify_cited": (OWN, "her imported chunks' vectors re-embedded in her own space (03 §3.5 T4)"),
    "_refresh_anchor": (SHARED, "app/hold/maintain_share.py adopt_anchor: one fetch a day per anchor URL"),
    "_heal_origin_missing": (OWN, "her documents' errors, keyed on her rowids, for the paths her own stages "
                                  "noted (one stat a path is the whole common input)"),
}


def twice() -> list[str]:
    """What is still done by each sister: the defects the rule names."""
    return sorted(k for k, (status, _w) in WORK.items() if status == TWICE)
