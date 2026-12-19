"""Which documents this node leaves to another peer (04 §4.5) — the embed
stage's half of rendezvous.

`share contribute` embeds only the parts this peer leads; the worker's own
embed stage under `embed = "all"` used to embed EVERY part, so a node
duplicated what the peers leading the other parts were embedding, and their
bundles landed as checks, not saved work (2026-10-19: the node embedded all
of gutenberg beside two contributing peers). The partition is now the
setting `embed = "p2p"` ("all p2p", 07 §7.8; operator, 2026-10-19), and
`all` ("all local") embeds every part again, by choice. Here, per
collection:

- 04 §4.5 (amended 2026-10-20, operator: "for the bounty list there is no
  leader"): the open parts are a bounty list any peer may embed; the
  ordering is the ORDER this peer walks it — the parts where it ranks first,
  then second, … (`contribute.work_order`) — widened one rank each time a
  round finds nothing left at the current rank (`widen`), and narrowed back
  to the first rank when the live set or the coverage changes. A part is
  left aside at any rank only while another producer is visibly on it (a
  bundle of theirs accepted within the part's time at their rate) or this
  peer is not eligible for it. It never waits: 840 open parts stalled for a
  seven-day cascade behind peers that would never embed them (2026-10-20);
- a document's part is found from the snapshot alone (05 §5.5): its slice
  and its `native_id` against the slice's sorted id ranges, by bisection;
- the index is rebuilt only when what decides it changes — the snapshot,
  the live set, the coverage rows — at most once a `REBUILD_S`; its cost is
  the number of PARTS, never the corpus (CLAUDE.md engineering rules).

Skipping is an optimisation, so every doubt embeds: a node that is not
itself live (no benchmark for the space yet) or alone skips nothing; a
document whose slice the manifest cannot name and whose id more than one
slice's ranges could hold is embedded; an id the order cannot place is
embedded. The worst case is the old behaviour — a duplicate — never a gap.
Read-only: nothing here writes the manifest (the parts' first-open times
are `share contribute`'s to record).
"""
from __future__ import annotations

import bisect
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from app.share import rendezvous

#: the index is reconsidered at most this often (the coverage map changes per
#: accepted bundle, the live set per digest interval — both far slower)
REBUILD_S = 60.0
#: 04 §4.5 (operator, 2026-10-20): a peer works at most this many open
#: parts at a time — the first of its order (`contribute.job_order`); when
#: one completes the next is admitted while the other is still running, so
#: the card never idles between jobs, and the other peers see this one on at
#: most two parts. Now the FLOOR of a batch, not its size (below)
JOBS = 2
#: THE JOB BATCH (operator, 2026-12-18: "IT IS A FUCKING JOB BATCH"; "Agree
#: on 2 10 minutes job batches, then after the first batch is done request
#: another batch so that when one batch ends you have more material to
#: process while requesting a new batch"; "This also ensures that if a node
#: goes offline the timeouts are more effective"): a batch is BATCH_S of this
#: peer's REAL work at its own benchmark (tokens per second), and the window
#: holds BATCHES of them. A part's real work is its snapshot tokens (chunks ×
#: ctx, the upper bound) times the collection's measured fill (`_fill`) —
#: gutenberg-nemo's bound is 11× its real tokens (745 per chunk, ctx 8,191).
#: A part the walk swept without finding work leaves the window (`sweep_ended`,
#: `_drained`) and the next part of the order takes its place while the other
#: batch is still being embedded. Never fewer than JOBS parts
BATCH_S = 10 * 60.0
BATCHES = 2
#: a sample of embedded documents gives the fill; read at most once an hour
FILL_SAMPLE = 2000
FILL_TTL_S = 3600.0
#: the bound on reading node.sqlite (the digests) from the embed selection
NODE_DB_TIMEOUT_MS = 250


@dataclass(frozen=True)
class _Part:
    lo: Any                # order_key of first_id
    hi: Any                # order_key of last_id
    skipped: bool          # open, and not this peer's at the current rank
    sid: str = ""          # its shard id (`coverage.shard_id`)


@dataclass(frozen=True)
class Skips:
    """Per slice, its parts sorted by `lo` (a slice's ranges partition its
    id space, 02 §2.2), and the column naming a document's slice when the
    collection slices by one key the manifest keeps."""
    order: str
    slice_column: str | None
    slices: Mapping[str, tuple[list[Any], list[_Part]]]   # slice -> (los, parts)
    skipped_parts: int
    #: the slice of a record with no value for the key (`slicing.unknown`,
    #: gutenberg's "lang=unknown")
    unknown_slice: str | None = None
    #: the rank this view admits up to, and the deepest rank any open part
    #: gives this peer — `widen` stops there (the rank form, without an order)
    rank_limit: int = 1
    max_rank: int = 1
    #: the job window (the order form): the parts admitted now, and how many
    #: of the order lie beyond them — `widen` advances by JOBS until none do
    admitted: tuple[str, ...] = ()
    beyond: int = 0
    #: the cache key of the collection, under which an admitted part a kept
    #: row belongs to is noted (`_seen`, `sweep_ended`)
    key: str = ""

    def _kept(self, part: _Part | None) -> bool:
        if part is None or part.skipped:
            return False
        if part.sid and self.key:
            seen = _seen.get(self.key)
            if seen is not None:
                seen.add(part.sid)
        return True

    def _part_in(self, slice_name: str, k) -> _Part | None:
        got = self.slices.get(slice_name)
        if got is None:
            return None
        los, parts = got
        i = bisect.bisect_right(los, k) - 1
        if i >= 0 and parts[i].lo <= k <= parts[i].hi:
            return parts[i]
        return None

    def skips(self, native_id: str, slice_value: str | None = None) -> bool:
        """Whether the document belongs to a part another live peer leads."""
        from app.hold.records import RecordsError, order_key
        try:
            k = order_key(str(native_id), self.order)
        except (RecordsError, ValueError, TypeError):
            return False
        if self.slice_column and slice_value not in (None, ""):
            part = self._part_in(f"{self.slice_column}={slice_value}", k)
            return bool(part and part.skipped) if not self._kept(part) else False
        if self.slice_column and self.unknown_slice and slice_value in (None, ""):
            part = self._part_in(self.unknown_slice, k)
            return bool(part and part.skipped) if not self._kept(part) else False
        holders = [p for p in (self._part_in(s, k) for s in self.slices) if p is not None]
        if len(holders) == 1 and self._kept(holders[0]):
            return False
        return len(holders) == 1 and holders[0].skipped

    def skips_row(self, row) -> bool:
        keys = row.keys() if hasattr(row, "keys") else ()
        value = row[self.slice_column] if self.slice_column and self.slice_column in keys else None
        return self.skips(row["native_id"], value)


def slice_column(codex) -> str | None:
    """The documents column naming a record's slice, when the collection is
    sliced by exactly one key that the manifest keeps (`lang` does; a
    binned `year` does not)."""
    keys = list((getattr(codex, "slicing", None) or {}).get("keys") or [])
    if len(keys) == 1 and keys[0] in ("lang",):
        spec = (codex.slicing or {}).get(keys[0])
        if not isinstance(spec, dict) or not spec.get("bins"):
            return keys[0]
    return None


def build(codex, snapshot, *, leaders: Mapping[str, str | None] | None = None, me: str | None,
          live: Sequence[rendezvous.Peer], ranks: Mapping[str, int | None] | None = None,
          rank_limit: int = 1, order: Sequence[str] | None = None, start: int = 0,
          jobs: int = JOBS, batch_tokens: float | None = None) -> Skips | None:
    """The index, or None when nothing is to be skipped: no snapshot, this
    node not live, no other live peer, or nothing left aside. `ranks` maps
    an open part's shard id (`coverage.shard_id`) to this peer's rank in its
    ordering, None where the part is left aside (`contribute.work_order`).
    With `order` (`contribute.job_order`, the parts this peer may take in
    the order it takes them) the window `order[start:start + jobs]` is
    admitted and every other open part is skipped for now — the operator's
    "up to 2 jobs at a time"; without it a part whose rank is above
    `rank_limit` is skipped for now. `leaders` is the 2026-10-19 form — the
    part's first peer — read as rank 1 for this peer's parts and 2 for the
    others. `batch_tokens` makes the window a JOB BATCH (`BATCH_S`): parts
    of the order are admitted from `start` until their tokens reach it,
    never fewer than `jobs`."""
    from app.hold.records import RecordsError, order_key
    from app.share import coverage as cov
    if snapshot is None or me is None:
        return None
    keys = {p.key for p in live}
    if me not in keys or len(keys) < 2:
        return None
    if ranks is None:
        ranks = {sid: (1 if lead == me else 2) for sid, lead in (leaders or {}).items() if lead is not None}
    window: set[str] | None = None
    beyond = 0
    if order is not None:
        start = max(0, min(int(start), len(order)))
        end = start + max(1, int(jobs))
        if batch_tokens is not None and batch_tokens > 0:
            tokens = {cov.shard_id(codex, f"{s.slice}/{s.n:05d}"): int(getattr(s, "tokens", 0) or 0)
                      for s in snapshot.shards}
            got = sum(tokens.get(sid, 0) for sid in order[start:end])
            while end < len(order) and got < batch_tokens:
                got += tokens.get(order[end], 0)
                end += 1
        window = set(order[start:end])
        beyond = max(0, len(order) - end)
    id_order = (getattr(codex, "slicing", None) or {}).get("order", "bytes")
    by_slice: dict[str, list[_Part]] = {}
    skipped = 0
    deepest = 1
    for s in snapshot.shards:
        sid = cov.shard_id(codex, f"{s.slice}/{s.n:05d}")
        if sid in ranks:
            rank = ranks[sid]
            if window is not None:
                is_skipped = sid not in window          # the job window, or not now
            else:
                is_skipped = rank is None or rank > rank_limit
            if rank is not None:
                deepest = max(deepest, rank)
        else:
            is_skipped = False               # closed, or not an open part this view knows
        try:
            part = _Part(order_key(s.first_id, id_order), order_key(s.last_id, id_order), is_skipped, sid)
        except RecordsError:
            continue
        by_slice.setdefault(s.slice, []).append(part)
        skipped += is_skipped
    if not skipped:
        return None
    slices = {}
    for name, parts in by_slice.items():
        parts.sort(key=lambda p: p.lo)
        slices[name] = ([p.lo for p in parts], parts)
    unknown = (getattr(codex, "slicing", None) or {}).get("unknown")
    return Skips(order=id_order, slice_column=slice_column(codex), slices=slices,
                 skipped_parts=skipped, unknown_slice=unknown if isinstance(unknown, str) else None,
                 rank_limit=rank_limit, max_rank=deepest,
                 admitted=tuple(sid for sid in (order or ()) if window is not None and sid in window),
                 beyond=beyond)


# ---- the worker's cached view ---------------------------------------------------

_cache: dict[str, tuple[float, tuple, Skips | None]] = {}
_cache_lock = threading.Lock()
#: collection key -> the start of the job window in this peer's order
#: (`widen` advances it by JOBS); 0 again whenever what decides the view
#: changes — a bundle accepted (a job done), a digest, the hour
_rank_limit: dict[str, int] = {}


#: collection key -> (snapshot id, hour, the parts this peer found nothing
#: left to embed in): a part stays OPEN until its bundle is accepted (the
#: publish pass, every 15 min), so a batch whose parts are all embedded here
#: would be re-admitted at every rebuild and the card would idle (the
#: gutenberg-nemo starvation, 2026-12-18). Drained parts leave the order
#: until the snapshot or the hour changes — a part that gains a candidate
#: again waits at most an hour, every doubt embeds after that
_drained: dict[str, tuple[str | None, int, set[str]]] = {}
#: collection key -> the parts admitted when the walk's current sweep began,
#: and the admitted parts a kept row belonged to since (`sweep_ended`)
_sweep: dict[str, set[str]] = {}
_seen: dict[str, set[str]] = {}
#: collection key -> (time read, fill)
_fill_cache: dict[str, tuple[float, float]] = {}


def _drained_of(key: str, snapshot_id, now: float) -> set[str]:
    hour = int(now // WINDOW_TICK_S)
    got = _drained.get(key)
    if got is None or got[0] != snapshot_id or got[1] != hour:
        got = (snapshot_id, hour, set())
        _drained[key] = got
    return got[2]


def _fill(key: str, con, codex, now: float) -> float:
    """Real tokens per bound token: the mean tokens of an embedded chunk over
    `space.ctx`, from at most FILL_SAMPLE embedded documents (a bounded read,
    once a FILL_TTL_S). 1.0 — the bound itself — when nothing says better."""
    hit = _fill_cache.get(key)
    if hit is not None and now - hit[0] < FILL_TTL_S:
        return hit[1]
    fill = 1.0
    try:
        ctx = float(getattr(getattr(codex, "space", None), "ctx", 0) or 0)
        tokens, chunks = con.execute(
            "SELECT SUM(tokens), SUM(chunks) FROM (SELECT tokens, chunks FROM documents "
            "WHERE embed_done = 1 AND chunks > 0 AND tokens > 0 LIMIT ?)", (FILL_SAMPLE,)).fetchone()
        if ctx > 0 and tokens and chunks:
            fill = min(1.0, max(1e-3, float(tokens) / float(chunks) / ctx))
    except Exception:   # noqa: BLE001 — no sample: the bound, a smaller batch, never a gap
        fill = 1.0
    _fill_cache[key] = (now, fill)
    return fill


def sweep_ended(collection) -> bool:
    """The walk reached the end of the candidates: every part admitted for
    the whole sweep in which no kept row was found is drained here (its
    documents embedded, its bundle not yet accepted) and leaves the window,
    so the next build admits the next part of the order while the rest of
    the window is still being embedded — the operator's two batches, one
    in hand while the next is requested. True when a part was drained."""
    key = str(getattr(collection, "manifest_path", "") or getattr(collection, "name", ""))
    with _cache_lock:
        hit = _cache.get(key)
        admitted = set(hit[2].admitted) if hit is not None and hit[2] is not None else set()
        began = _sweep.get(key)
        done = (began & admitted) - _seen.get(key, set()) if began is not None else set()
        got = _drained.get(key)
        if done and got is not None:
            got[2].update(done)
            _cache.pop(key, None)
        else:
            done = set()
        _sweep[key] = admitted
        _seen[key] = set()
        return bool(done)


def next_batch(collection) -> bool:
    """The embed stage found nothing in its batch: every part admitted now
    is drained here (embedded, its bundle not yet accepted), so the next
    build admits the next batch of the order. True when the view moved —
    the caller then walks again at once instead of idling."""
    key = str(getattr(collection, "manifest_path", "") or getattr(collection, "name", ""))
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and hit[2] is not None and hit[2].admitted:
            got = _drained.get(key)
            if got is not None:
                got[2].update(hit[2].admitted)
                _cache.pop(key, None)
                return hit[2].beyond > 0
        if hit is None or hit[2] is None:
            return False                   # no view, nothing skipped: nothing to move
    before = rank_limit_of(collection)
    return widen(collection) != before


def widen(collection) -> int:
    """The embed stage found nothing in its current jobs: admit the next
    JOBS of the order at the next build (the cache is dropped). Returns the
    new start; unchanged when nothing lies beyond the window."""
    key = str(getattr(collection, "manifest_path", "") or getattr(collection, "name", ""))
    with _cache_lock:
        hit = _cache.get(key)
        current = _rank_limit.get(key, 0)
        if hit is not None and (hit[2] is None or hit[2].beyond <= 0):
            return current                 # nothing left aside, or nothing beyond: no further
        # past the whole batch admitted now (`BATCH_S`), at least JOBS parts
        step = max(JOBS, len(hit[2].admitted)) if hit is not None and hit[2] is not None else JOBS
        _rank_limit[key] = current + step
        _cache.pop(key, None)
        return current + step


#: grace windows run in days (`update.grace_days`); a leader whose window
#: ran out with nothing changing but the clock is noticed within this
WINDOW_TICK_S = 3600.0


def _fingerprint(snapshot, live: Sequence[rendezvous.Peer], con, now: float) -> tuple:
    try:
        n, last = con.execute(
            "SELECT COUNT(*), MAX(accepted_at) FROM coverage").fetchone()
    except Exception:   # noqa: BLE001 — no coverage table yet: nothing accepted
        n, last = 0, None
    return (getattr(snapshot, "snapshot_id", None),
            tuple(sorted((p.key, p.benchmark) for p in live)), int(n or 0), last,
            int(now // WINDOW_TICK_S))


def skip_test(collection, con, *, root: Path | None = None, now: float | None = None,
              node_con=None, own_key: str | None = None,
              live: Sequence[rendezvous.Peer] | None = None,
              snapshot=None) -> Callable[[Any], bool] | None:
    """`row -> bool` for the embed stage's candidates, or None when nothing
    is skipped (the stage then runs exactly as before). Never raises: any
    failure to read the inputs skips nothing, logged by the caller's
    absence of a filter, never by an error on a document."""
    codex = getattr(collection, "codex", None)
    if codex is None:
        return None
    key = str(getattr(collection, "manifest_path", "") or collection.name)
    now = time.time() if now is None else now
    with _cache_lock:
        hit = _cache.get(key)
    if hit is not None and now - hit[0] < REBUILD_S and live is None:
        # the hot path: the embed stage asks every round; the inputs (digests,
        # statements, the coverage map) are read at most once a REBUILD_S
        return None if hit[2] is None else hit[2].skips_row
    try:
        from app.engines import collections as collections_mod
        from app.hold import collection as col
        from app.share import contribute, coverage as cov, seeder
        root = Path(root) if root is not None else collections_mod.louise_root() / "collections"
        if snapshot is None:
            snapshot = seeder.current_snapshot(col.shard_dir_of(root, collection.name))
        if own_key is None:
            from app.store import identity
            own_key = identity.own()
        if live is None:
            from contextlib import closing
            from app.share import peers
            own = cov.own_benchmarks(root, collection.name, codex, own_key)
            if node_con is None:
                with closing(peers.connect()) as nc:
                    # a pipeline thread never waits without a bound: a locked
                    # node.sqlite costs NODE_DB_TIMEOUT_MS, then skips nothing
                    nc.execute(f"PRAGMA busy_timeout = {int(NODE_DB_TIMEOUT_MS)}")
                    live = cov.live_peers(codex, nc, now=now, own_key=own_key, own_benchmarks=own)
            else:
                live = cov.live_peers(codex, node_con, now=now, own_key=own_key, own_benchmarks=own)
        fp = _fingerprint(snapshot, live, con, now)
        if hit is not None and hit[1] == fp:
            skips = hit[2]                       # nothing that decides it moved
            with _cache_lock:
                _cache[key] = (now, fp, skips)
        else:
            from app.share import counting
            # a part is counted once whatever covers it (04 §4.5: the union
            # of its bundles' chunk ids; deprecated copies toward nothing);
            # named only when there is something to name
            try:
                extra = {k: v for k, v in counting.view_kwargs(root, collection.name, codex, con).items() if v}
            except counting.CoverageUnknown:
                # every doubt embeds (module docstring): no union, so nothing
                # is skipped on a count nobody can trust — the publish pass,
                # which reads the same count, logs why
                extra = {}
            except Exception:   # noqa: BLE001 — the sum, as before: a count that fails disables no skip
                extra = {}
            ranks = contribute.work_order(codex, snapshot, con, me=own_key, live=live, now=now, **extra) \
                if snapshot is not None else {}
            order = contribute.job_order(codex, snapshot, con, me=own_key, live=live, now=now, **extra) \
                if snapshot is not None else []
            # THE JOB BATCH (`BATCH_S`): the parts admitted add up to hours of
            # this peer's own work, not two parts that are gone in minutes
            mine = next((p for p in live if p.key == own_key), None)
            batch = mine.benchmark * BATCH_S * BATCHES / _fill(key, con, codex, now) \
                if mine is not None and mine.benchmark > 0 else None
            with _cache_lock:
                # the parts drained here leave the order (`_drained`); the
                # batch is then the head of what is left, so a bundle accepted
                # (the view rebuilt) never brings a done part back
                drained = _drained_of(key, getattr(snapshot, "snapshot_id", None), now)
                order = [sid for sid in order if sid not in drained]
                _rank_limit[key] = 0
            skips = build(codex, snapshot, ranks=ranks, me=own_key, live=live, order=order, start=0,
                          batch_tokens=batch)
            if skips is not None:
                skips = replace(skips, key=key)
                with _cache_lock:
                    _seen.setdefault(key, set())
            with _cache_lock:
                _cache[key] = (now, fp, skips)
    except Exception:   # noqa: BLE001 — any doubt embeds (module docstring)
        # cached like a success: a locked node.sqlite or an unreadable digest
        # costs its timeout once a REBUILD_S, never every round (review of
        # 45535ea)
        with _cache_lock:
            _cache[key] = (now, ("unreadable",), None)
        return None
    return None if skips is None else skips.skips_row


def rank_limit_of(collection) -> int:
    """Where the job window starts in this peer's order now (tests, the card)."""
    key = str(getattr(collection, "manifest_path", "") or getattr(collection, "name", ""))
    with _cache_lock:
        return _rank_limit.get(key, 0)


def reset_cache() -> None:
    with _cache_lock:
        _cache.clear()
        _rank_limit.clear()
        _drained.clear()
        _sweep.clear()
        _seen.clear()
        _fill_cache.clear()