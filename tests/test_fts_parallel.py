"""The text leg searches its language groups and their variants AT ONCE
(München, 2026-11-09: wikipedia's ten groups one after the other cost
13.2 s a variant, 19-25 s an Ask) — and the fusion sees exactly what the
serial loop gave it (invariant 3)."""
from __future__ import annotations

import threading
import time

import pytest

from app.engines import collections as collections_mod, llm
from app.store import db, fts
from app.ask import language_plan, retrieval

GROUPS = ["de", "en", "fr", "it"]


def _run(monkeypatch, threads: int) -> tuple[list, float, int]:
    c = collections_mod.default_collection()
    monkeypatch.setattr(retrieval, "FTS_THREADS", threads)
    monkeypatch.setattr(fts, "existing_groups", lambda collection=None: list(GROUPS))
    monkeypatch.setattr(fts, "names_capable", lambda collection: False)
    monkeypatch.setattr(fts, "group_languages", lambda group, collection=None: [group])
    monkeypatch.setattr(language_plan.LanguagePlan, "searches", lambda self, g: True)
    monkeypatch.setattr(language_plan.LanguagePlan, "variants",
                        lambda self, g, held, main=None: [self.core, f"{self.core} ({g})"])
    monkeypatch.setattr(language_plan.LanguagePlan, "lang_filter", lambda self, g: None)
    monkeypatch.setattr(llm, "language_restriction", lambda q: ([], q))
    live, peak, lock = [0], [0], threading.Lock()

    def search_records(group, q, limit, collection=None, langs=None, **kw):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.15)
        with lock:
            live[0] -= 1
        n = GROUPS.index(group) * 10 + (0 if "(" not in q else 5)
        return [{"score": 1.0 / (1 + i), "book_id": n + i, "chunk_id": f"x:{n + i}:0:1", "chapter": group,
                 "lang": group, "text": q, "source": f"fts:{group}"} for i in range(3)]
    monkeypatch.setattr(fts, "search_records", search_records)
    t0 = time.monotonic()
    out = retrieval._search_one_collection(db.connect(c), c, "Cesare", 5, "fts", False, set(),
                                           language_plan.plan("Cesare", [c], False))
    return [retrieval.record_of(m) for m in out["merged"]], time.monotonic() - t0, peak[0]


def test_the_groups_and_variants_run_at_once_and_fuse_as_the_serial_loop_did(isolated_config, monkeypatch):
    serial, t_serial, peak_serial = _run(monkeypatch, 1)
    parallel, t_parallel, peak_parallel = _run(monkeypatch, 8)
    assert peak_serial == 1 and peak_parallel == 8, "four groups x two variants at once"
    assert parallel == serial, "the same lists in the same order: the same fusion"
    assert t_parallel < t_serial / 3, (t_parallel, t_serial)


@pytest.mark.parametrize("text_s,vector_s", [(0.3, 0.3), (0.3, 0.0), (0.0, 0.3)],
                         ids=["together", "vectors-answer-first", "text-answers-first"])
def test_the_vector_leg_runs_beside_the_text_leg_and_fuses_after_it(isolated_config, monkeypatch,
                                                                     text_s, vector_s):
    """Operator, 2026-11-28: "fts and dense are run in parallel" (wikipedia's
    20,074 ms of text THEN 13,344 ms of vectors, ask-card-workflow.md). The
    vector leg starts with the text leg; its list still reaches the fusion
    after the text leg's, so the merged list is the serial one — whichever
    leg answers first (invariant 4 (5): the same query and data, the same
    order; staging of f616b5e, 2026-11-29, saw the vector leg ask first)."""
    from app.hold import copy_state
    from app.engines import embeddings
    c = collections_mod.default_collection()
    monkeypatch.setattr(retrieval, "FTS_THREADS", 8)
    monkeypatch.setattr(fts, "existing_groups", lambda collection=None: ["en"])
    monkeypatch.setattr(fts, "names_capable", lambda collection: False)
    monkeypatch.setattr(fts, "group_languages", lambda group, collection=None: [group])
    monkeypatch.setattr(language_plan.LanguagePlan, "searches", lambda self, g: True)
    monkeypatch.setattr(language_plan.LanguagePlan, "variants", lambda self, g, held, main=None: [self.core])
    monkeypatch.setattr(language_plan.LanguagePlan, "lang_filter", lambda self, g: None)
    monkeypatch.setattr(llm, "language_restriction", lambda q: ([], q))
    monkeypatch.setattr(copy_state, "vector_leg_withheld", lambda collection: None)
    spans, lock = {}, threading.Lock()

    def hit(n, src):
        return {"score": 1.0 / (1 + n), "book_id": n, "chunk_id": f"x:{n}:0:1", "chapter": "", "lang": "en",
                "text": "t", "source": src}

    def text(group, q, limit, collection=None, langs=None, **kw):
        t0 = time.monotonic()
        time.sleep(text_s)
        with lock:
            spans["fts"] = (t0, time.monotonic())
        return [hit(i, "fts:en") for i in (1, 2, 3)]

    def vectors(query, limit, collection=None, langs=None, **kw):
        t0 = time.monotonic()
        time.sleep(vector_s)
        with lock:
            spans["dense"] = (t0, time.monotonic())
        return [hit(i, "dense") for i in (3, 4, 5)]
    monkeypatch.setattr(fts, "search_records", text)
    monkeypatch.setattr(embeddings, "search_records", vectors)
    out = retrieval._search_one_collection(db.connect(c), c, "Cesare", 5, "hybrid", False, set(),
                                           language_plan.plan("Cesare", [c], False))
    # SIDE BY SIDE, shown by the legs' own intervals intersecting, never by a
    # wall-time bound: staging of 617cda3 (2026-11-30, the container's
    # --cpu-shares) took 0.555 s against a 0.55 s bound with the legs overlapping
    if text_s and vector_s:
        assert spans["dense"][0] < spans["fts"][1] and spans["fts"][0] < spans["dense"][1], \
            "side by side, not one after the other: their intervals intersect"
    merged = [retrieval.record_of(m) for m in out["merged"]]
    expected = retrieval._merge_rrf([[hit(i, "fts:en") for i in (1, 2, 3)], [hit(i, "dense") for i in (3, 4, 5)]],
                                    max(5, 0, 20), own={0}, query_lang=None)
    assert merged == [retrieval.record_of(m) for m in expected], "the text leg's list first, as before"
    assert "dense" in out["timings"] and "fts" in out["timings"]
