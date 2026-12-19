"""A vector index's segments (app/store/index_segments.py): which of the newest
deltas a refresh merges, and when the base is trained again — each a COST
rule, so each tested by what it rewrites (docs/notes/scheduling.md §6, 7)."""
from __future__ import annotations

import math

import pytest

from app.store import index_segments as seg


@pytest.mark.parametrize("rows, most, k", [
    ([100], 8, 0),                         # the base alone
    ([100, 5], 8, 0),
    ([100, 5, 5], 8, 2),                   # equal tiers fold
    ([100, 10, 5], 8, 0),                  # a smaller newer one waits
    ([100, 10, 5, 5], 8, 3),               # 5 + 5 = 10: the whole run
    ([100, 40, 10, 5, 5], 8, 3),           # 40 > 20: it stays
    ([100, 1, 1, 1], 3, 3),                # 1 + 1, then 1 <= 2: the whole run
    ([100, 64, 32, 16, 8, 4, 2, 1], 5, 4),  # the ceiling takes the newest that bring it to 5
])
def test_which_deltas_merge(rows, most, k):
    assert seg.merge_count(rows, most) == k


def test_the_base_is_never_merged():
    assert seg.merge_count([5, 100, 100], 8) == 2
    assert all(seg.merge_count([1] + [1] * n, 2) <= n for n in range(1, 20))


def _rewritten(rows_added: int, per_refresh: int, most: int) -> tuple[int, int]:
    """Rows written by the merges while `rows_added` arrive in refreshes of
    `per_refresh`, over a base the size of what arrives (the retrain bound)."""
    per, written, widest = [rows_added], 0, 1
    for _ in range(rows_added // per_refresh):
        per.append(per_refresh)
        k = seg.merge_count(per, most)
        if k:
            m = sum(per[-k:])
            per, written = per[:-k] + [m], written + m
        widest = max(widest, len(per))
    return written, widest


def test_a_row_is_rewritten_about_log2_times_never_once_per_merge():
    """wikidata's growth, 500k rows a refresh over a 34.7M base: the old rule
    (every delta merged past 4) wrote 425M rows for 34.5M added; the tiers
    write each row about log2(34.5M / 500k) = 6 times, at most 8 segments."""
    added, r = 34_500_000, 500_000
    written, widest = _rewritten(added, r, 8)
    assert written / added <= math.log2(added / r) + 1
    assert widest <= 8


def test_the_base_is_trained_again_once_the_table_doubled():
    assert not seg.retrain_due([1000], 2)
    assert not seg.retrain_due([1000, 400, 500], 2)
    assert seg.retrain_due([1000, 600, 400], 2)
    assert seg.retrain_due([145_000, 34_575_642], 2), "wikidata on 2026-12-01"
    assert not seg.retrain_due([1000, 5000], 0), "0: never"


@pytest.mark.parametrize("name, partitions, wanted, rows, due", [
    # München's survey, 2026-12-01: what each held collection's base has, and what its rows ask for
    ("wikidata", 512, 4096, 34_891_377, True),
    ("gutenberg", 452, 4096, 10_489_255, True),   # trained at ~204k rows, grown by folding to 9.9M
    ("pubmed", 2748, 4096, 41_479_784, False),
    ("wikipedia", 4096, 4096, 152_569_227, False),
    ("Normattiva", 2048, 2048, 7_958_446, False),
    ("a small table's few partitions", 4, 256, 700, False),
    ("no count", None, 4096, 10**7, False),
])
def test_a_base_grown_by_folding_is_known_by_its_partitions(name, partitions, wanted, rows, due):
    assert seg.undersized(partitions, wanted, rows) is due, name
