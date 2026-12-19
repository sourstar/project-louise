"""A hit on a DEGRADED document is returned as the document in use in its
place (`degraded.by`, app/store/db.py).

WHY (operator, 2026-12-13, on Wikipedia's archive layer: "Keep the old
embeddings as long as the updated articles are not re-embedded with cdc
chunker. The articles remain searchable until then; the updated version is
returned"). At parser 7 a page the dump run holds is read from the dump
(layer 2, cdc); its archive document (layer 1) is degraded `by` that twin
and KEEPS its vectors and index entries until the twin is embedded, or
declined for good (operator, 2026-12-15; tools/wikipedia_supersede.py
`--retire` removes them then). Meanwhile a
search that reaches the page through the archive's vectors or text answers
with the twin: its record, title and link, one record with the twin's own
hits (`record`), the archive chunk that matched kept as the passage, with
its own chunk id — its provenance (imported, verified) is that chunk's.

Any degraded document is mapped the same way: `by` is "the document in use
in its place" by definition. EUR-Lex's withdraws its index entries and
vectors when it degrades one, so nothing of it reaches a search; where
something does, it is the successor that answers, never the retired form.

A `by` that is not held in scope maps nothing: the hit stays its own.
"""
from __future__ import annotations

from typing import Iterable

#: the reason a document is degraded while its vectors serve its successor
SERVED_WHY = ("an earlier form of the same page: its vectors and index entries answer for its "
              "successor until that one is embedded")

#: a fused hit's record when it is not its chunk's (app/ask/retrieval.py `record_of`)
RECORD = "record"
#: the degraded document a mapped hit was found through
VIA = "superseded"

_CHUNK = 500


def _uid_of(hit: dict) -> str | None:
    cid = hit.get("chunk_id")
    return str(cid).rsplit(":", 2)[0] if cid else None


def successors(con, uids: Iterable[str]) -> dict[str, str]:
    """`{degraded uid: the uid in its place}`, for those of `uids` degraded
    by a document held in scope. Primary-key reads, `_CHUNK` at a time."""
    want = sorted(set(uids))
    out: dict[str, str] = {}
    for i in range(0, len(want), _CHUNK):
        part = want[i:i + _CHUNK]
        marks = ",".join("?" * len(part))
        out.update((r[0], r[1]) for r in con.execute(
            f"SELECT d.uid, d.by FROM degraded d JOIN documents t ON t.uid = d.by AND t.in_scope = 1 "
            f"WHERE d.uid IN ({marks})", part))
    return out


def remap(con, lists: list[list[dict]]) -> int:
    """In place: every hit of `lists` on a degraded document answers as its
    successor — `record` and `book_id` the successor's, `superseded` the
    degraded uid. How many hits moved. A manifest without the `degraded`
    table, or one that cannot be read, maps nothing (never a failed search)."""
    uids = {u for hits in lists for h in hits if (u := _uid_of(h)) and RECORD not in h}
    if not uids:
        return 0
    try:
        by = successors(con, uids)
    except Exception:   # noqa: BLE001 — the hits as they are
        return 0
    if not by:
        return 0
    moved = 0
    for hits in lists:
        for h in hits:
            uid = _uid_of(h)
            if uid not in by or RECORD in h:
                continue
            succ = by[uid]
            h[RECORD], h[VIA] = succ, uid
            native = succ.split(":", 1)[1] if ":" in succ else succ
            if "book_id" in h and native.isdecimal():
                h["book_id"] = int(native)
            moved += 1
    return moved
