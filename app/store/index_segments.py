"""A vector index's SEGMENTS — Lance's base and the deltas a refresh writes
over its centroids — and the two rules that keep their cost with the work
(München, 2026-12-01, wikidata: 34.7M rows in 512 partitions, the base
trained when the table held ~100k rows; every merge of its deltas rewrote
~9 GB, 05:03 and again 06:34; a query 2.9 s, compute over partitions of up
to 1.4M rows).

MEASURED (lance 9.0.1, a toy table here): `optimize_indices(
num_indices_to_merge=k)` merges the k NEWEST segments and never retrains,
so a refresh that merged every delta past a cap rewrote every row added
since the base, at every merge, and every row added sat in centroids
trained on the base's rows alone.

THE STANDARD, for the deltas: the logarithmic method of Bentley & Saxe
(1980), the size-tiered compaction of LSM trees: merge the newest deltas
only while each is no larger than the newer ones together, a binary
counter of segments. A row is rewritten about log2(rows added / refresh)
times, and a merge costs with the rows it folds, never with the table.
Simulated for wikidata's growth (500k rows a refresh, 34.5M added over a
34.7M base): 149.5M rows written under the tiers with a ceiling of 8
segments (7 at most), 425M under the old merge-everything rule with a cap
of 4 — and that only because a retrain bounds it — 871.5M under the tiers
held to 4 (the ceiling forces the small merges the tiers avoid).

AND FOR THE BASE: trained again once the rows added since it outnumber it
(`growth`, 2 by default): a geometric schedule, as a growing array doubles,
so the training costs about twice the final table in all, and a delta tier
never outgrows the base. Lance's own `retrain=True` keeps the partition
count and is deprecated; a retrain is `vector_index.build`, sized by the
table as it is.
"""
from __future__ import annotations

from collections.abc import Sequence


def merge_count(rows: Sequence[int], most: int) -> int:
    """How many of the NEWEST deltas one merge folds into one (0: none).
    `rows`: the rows of each segment as Lance lists them, the base first
    (`num_indexed_rows_per_delta`). The base is never merged. The tiers
    first; then, where the segments would still be more than `most`, as
    many of the newest as bring them to `most`."""
    deltas = [int(r) for r in rows[1:]]
    if not deltas:
        return 0
    k, total = 1, deltas[-1]
    while k < len(deltas) and deltas[-k - 1] <= total:
        total += deltas[-k - 1]
        k += 1
    k = k if k >= 2 else 0
    need = len(deltas) + 2 - max(2, int(most))   # merging this many leaves `most` segments
    if 1 + len(deltas) > most and need > k:
        k = need
    return k


def retrain_due(rows: Sequence[int], growth: float) -> bool:
    """The rows added since the base (its deltas') reach `growth` - 1 times
    the base's own: the table outgrew the centroids it was trained on."""
    if not rows or growth <= 1.0:
        return False
    base, added = int(rows[0]), sum(int(r) for r in rows[1:])
    return base > 0 and added > 0 and added >= (growth - 1.0) * base


#: a base with fewer than 1 / UNDERSIZED of the partitions its table asks for
#: is trained again ...
UNDERSIZED = 2.0
#: ... where its partitions hold more rows on average than Lance's own target
#: (IvfPq's `target_partition_size`, 8192 by default): a small table's few
#: large-enough partitions are left as they are
LANCE_PARTITION_ROWS = 8192


def undersized(partitions: int | None, wanted: int, rows: int, factor: float = UNDERSIZED) -> bool:
    """The base has fewer than 1/`factor` of the partitions the table's size
    asks for (`vector_index.partitions_for`), each holding more than Lance's
    target on average: a base trained small and GROWN BY FOLDING, which
    `retrain_due` cannot see — before 2026-10-23 a refresh folded the new
    rows into the newest index, its centroids kept. München's survey,
    2026-12-01: gutenberg 452 partitions (trained at ~204k rows) for 10.5M
    rows, 4096 asked, 9x, 23k rows a partition; wikidata 512, 8x, 68k; pubmed
    2748 of 4096, 1.5x, and wikipedia, Normattiva, legi_F at their size: not."""
    if not partitions:
        return False
    return int(wanted) >= factor * int(partitions) and int(rows) > LANCE_PARTITION_ROWS * int(partitions)
