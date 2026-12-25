"""Coverage BY POSSESSION (04 §4.5, amended 2026-10-22).

A record of a part is covered when some accepted bundle held here holds its
uid with the record's CURRENT content_hash — this collection's bundles and
those of the collections it was re-minted from in the same space (the carry
predecessors, `contribute.predecessors`), whatever the shard key a bundle
was filed under. 03 §3.5: a bundle is admissible by what it was computed
FROM (space and per-record content_hash); "the collection_id and
snapshot_id in the header are provenance … and gate nothing".

Why (gutenberg, parser 9 → 10, 2026-10-22): the re-mint re-cut the parts
(222 of 1,639 identical; a bundle may span two new ones), the carry cleared
the predecessor's coverage, and the node's held path bundled and signed as
its own 117 parts whose every record the predecessor's bundles already held
— 259 of them only in another producer's. Counting by the bundle's shard key
could not see the predecessor's 2,976 bundles at all; counting by
possession sees 75,063 of the 79,658 records covered, and the 4,595 left are
the changed (133), the new and the never-bundled — the only work there is.

PER PART, never the whole collection (2026-11-08). The index of every uid
of every accepted bundle (`index`, kept for tools and tests) costs ~680 B a
uid held — 25 GiB for pubmed's 40 M — and the worker built it on its first
embed after a start and kept it (the node's memray: 11.54 GB under
`_index_cold`, the worker OOM-killed every 3–6 min). Every path of the worker
now asks for ONE part (`part_possession`): the accepted rows filed under the
part's slice, found by the coverage table's own B-tree (`idx_coverage_shard`
on `shard`, a range per prefix), narrowed to those whose uid range meets the
part's, and those bundles' `possession.json`, each read once and kept in the
process's one byte-budgeted read cache (app/engines/backend.py `read_cache`). A
round reads only the parts it works on; memory is the cache's budget,
whatever the collection's size. What it does not see: a bundle filed under
ANOTHER slice than the record's (a predecessor sliced otherwise) — the record
is then embedded or bundled again, the safe direction.

Cost: each part's uids and hashes are read once per part ROOT (a part never
changes under its root), the chunks per record come from the manifest, and
the passes over every part (`covered`, `offered_by_part`) are memoised per
fingerprint (one aggregate query) and snapshot — and PER PART by the
accepted rows that meet it, so a new bundle costs the parts it meets, and a
part nothing held meets is never read. The one value not fixed by those
keys is a covered record's `chunks` in the manifest, read when its part was
last counted (a part's possession is the bundles that hold it, made from
records already cut).
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Sequence

from app.format import single_flight

INDEX = "possession-index.json"
PARTS = "part-uids"

#: (collection dir) -> (fingerprint, Possession) for this process
_memo: dict[str, tuple[str, "Possession"]] = {}
#: (collection dir) -> the lock its cold build is made under: ONE thread
#: builds, the others wait for its memo. Without it each of the embed
#: stage's threads built the whole index at once after a restart — four
#: copies of pubmed's, the worker at 46 GB and OOM-killed (München's py-spy,
#: 2026-10-30: all four threads in `index`)
_build_locks: dict[str, Any] = {}
_build_locks_lock = __import__("threading").Lock()
#: (collection dir, fingerprint, snapshot) -> covered chunks per part, the last one
_covered_memo: dict[tuple[str, str, str], dict[str, int]] = {}
#: (collection dir) -> index rebuilds in this process
REBUILDS: dict[str, int] = {}


class Possession(dict):
    """uid -> [content hashes] the accepted bundles held here hold for it
    (a dict, so `covered_uids` reads it as it always has), with:
    `bundles`: (uid, hash) -> bundle ids holding it (the digest's listing);
    `producers`: bundle id -> producer (own work, by key);
    `fileless`: slice -> [(uid_first, uid_last, producer)] of the
    PREDECESSORS' accepted rows with no files here (the compare path)."""

    def __init__(self, held=(), bundles=None, producers=None, fileless=None, shards=None):
        super().__init__(held)
        self.bundles: dict[str, dict[str, list[str]]] = bundles or {}
        self.producers: dict[str, str] = producers or {}
        self.fileless: dict[str, list[list[str]]] = fileless or {}
        #: bundle id -> the shard it is filed under (`contribute.bundle_dir`)
        self.shards: dict[str, str] = shards or {}
        #: the accepted rows this view was made of (`part_possession`): the
        #: same rows are the same possession; None for one made otherwise
        self.rows_key: tuple | None = None

    def to_json(self) -> dict[str, Any]:
        return {"held": dict(self), "bundles": self.bundles, "producers": self.producers,
                "fileless": self.fileless, "shards": self.shards}

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "Possession":
        return cls(d["held"], d.get("bundles") or {}, d.get("producers") or {}, d.get("fileless") or {},
                   d.get("shards") or {})


def _share_dir(root: Path, name: str) -> Path:
    return Path(root) / name / "state" / "share"


def prefixes(root: Path, name: str, codex) -> list[str]:
    """The shard-id prefixes whose rows count: this collection's and its
    same-space predecessors' (unkeyed rows, app/hold/carry.py; a fresh
    peer's foreign-headed bundles, app/share/accept.py)."""
    from app.share import contribute
    return [f"{cid}/{codex.space_segment}/" for cid in (codex.collection_id, *contribute.predecessors(root, name))]


def _fingerprint(con, pre: Sequence[str], segments: Sequence[str] = ()) -> str:
    """ONE aggregate over the coverage table, whatever the number of
    predecessors (a per-round cost must not grow with a list), over the
    ACCEPTED rows alone — the only ones the index reads: their count, the
    highest and the sum of their rowids, the latest acceptance; and the
    prefixes and segments the index reads by.

    The aggregate covered every row until 2026-11-08, and a neighbour's
    claim (`coverage.claim`, a row with no acceptance, recorded from each
    digest) changed it: pubmed's whole index — every uid of every accepted
    bundle — was built again for a claim it cannot hold (the node's memray:
    14.55 GB allocated under `_index_cold` in 81 s, docs/notes/STATUS.md)."""
    h = hashlib.sha256(("|".join(segments) + "#" + "|".join(pre)).encode())
    accepted, top, total, last = con.execute(
        "SELECT COUNT(*), MAX(rowid), TOTAL(rowid), MAX(accepted_at) FROM coverage "
        "WHERE accepted_at IS NOT NULL").fetchone()
    h.update(f"{accepted}|{top}|{total}|{last}".encode())
    return h.hexdigest()


def _fingerprint_of(root: Path, name: str, codex, con) -> str:
    segs = tuple(getattr(codex, "admitted_segments", ()) or ()) or (codex.space_segment,)
    return _fingerprint(con, prefixes(root, name, codex), segs)


def index(root: Path, name: str, codex, con) -> "Possession":
    """What the accepted bundles held here hold (`Possession`), read through
    `contribute.bundle_dir` — every admitted space segment (the A1f twin
    filed 1,743 of the node's bundles under 5ac3c581, and a fixed path read
    them as missing). Cached on disk and in the process; rebuilt when the
    coverage table changes. THE WHOLE COLLECTION AT ONCE, ~680 B a uid: for
    tools and tests — the worker asks `part_possession` (the module's
    docstring)."""
    from app.share import contribute
    pre = prefixes(root, name, codex)
    own = pre[0]
    segs = tuple(getattr(codex, "admitted_segments", ()) or ()) or (codex.space_segment,)
    fp = _fingerprint(con, pre, segs)
    key = str(Path(root) / name)
    got = _memo.get(key)
    if got and got[0] == fp:
        return got[1]
    with _build_locks_lock:
        # re-entrant: a build that asks the index again on its own thread
        # (a hook, a nested caller) builds again, as before, rather than wait
        # on itself; other threads still wait for the one build
        lock = _build_locks.setdefault(key, __import__("threading").RLock())
    with lock:
        got = _memo.get(key)            # built by the thread this one waited for
        if got and got[0] == fp:
            return got[1]
        return _index_cold(root, name, codex, con, pre, own, fp, key)


def _index_cold(root: Path, name: str, codex, con, pre, own, fp: str, key: str) -> "Possession":
    """`index`'s build, under its collection's lock: from the on-disk cache
    when it matches the fingerprint, else from the bundles' files."""
    from app.share import contribute
    path = _share_dir(root, name) / INDEX
    try:
        cached = json.loads(path.read_bytes())
        if cached.get("fingerprint") == fp and "shards" in (cached.get("index") or {}):
            result = Possession.from_json(cached["index"])
            _memo[key] = (fp, result)
            return result
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        pass
    t0 = time.perf_counter()
    held: dict[str, set[str]] = {}
    bundles: dict[str, dict[str, list[str]]] = {}
    producers: dict[str, str] = {}
    fileless: dict[str, list[list[str]]] = {}
    shards: dict[str, str] = {}
    by_cid = {p.split("/", 1)[0]: p for p in pre}
    for bundle_id, shard, producer, first, last in con.execute(
            "SELECT bundle_id, shard, producer, uid_first, uid_last FROM coverage WHERE accepted_at IS NOT NULL"):
        p = by_cid.get(shard.split("/", 1)[0])
        if p is None or not shard.startswith(p):
            continue                           # another collection's, not a predecessor: nothing here
        sid = shard[len(p):]
        try:
            got_ = json.loads((contribute.bundle_dir(root, name, codex, sid, bundle_id)
                               / "possession.json").read_bytes())
        except (OSError, ValueError):
            if p != own and first and last:
                fileless.setdefault(sid.rsplit("/", 1)[0], []).append([first, last, producer or ""])
            continue                           # no files here: covers nothing
        producers[bundle_id] = producer or ""
        shards[bundle_id] = sid
        for uid, h in got_.items():
            held.setdefault(uid, set()).add(h)
            bundles.setdefault(uid, {}).setdefault(h, []).append(bundle_id)
    result = Possession({u: sorted(hs) for u, hs in held.items()}, bundles, producers, fileless, shards)
    path.parent.mkdir(parents=True, exist_ok=True)
    # a temp file of its OWN, as `part_records`' (f386934): the worker's round
    # and a CLI `hold vectors show` rebuild the index at once when a bundle
    # lands, and one shared `.json.tmp` let the second rename find nothing
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps({"fingerprint": fp, "index": result.to_json()}).encode())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    _memo[key] = (fp, result)
    # every rebuild said, with its cost: a fetch beat that accepts bundles
    # one by one rebuilds once per bundle (review, 2026-10-22), and this
    # line is what shows whether that costs anything
    REBUILDS[key] = REBUILDS.get(key, 0) + 1
    print(f"{time.strftime('%H:%M:%S')} [{name} info:share] possession index rebuilt "
          f"(#{REBUILDS[key]} in this process): {len(producers)} bundles held, "
          f"{len(result)} uids, in {(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)
    return result


# ---- one part at a time (the worker's paths) ----------------------------------

#: the accepted rows of ONE prefix's slice — a range of the coverage table's
#: `idx_coverage_shard` (tests/share/test_possession_parts.py checks its plan)
PART_ROWS_SQL = ("SELECT rowid, bundle_id, shard, producer, uid_first, uid_last FROM coverage "
                 "WHERE shard >= ? AND shard < ? AND accepted_at IS NOT NULL")
#: a parsed `possession.json` against its file's bytes: a dict of uid -> hash
#: strings, measured ~4 bytes held for each byte read (200,000 uids)
MAP_BYTES_PER_BYTE = 4


def _cache(name: str):
    from app.engines.backend import read_cache
    return read_cache(name)


#: one held bundle's possession (uid -> content_hash), by its directory — a
#: bundle directory is immutable and named by its id (09 §9.7)
_bundle_maps = _cache("possession bundles")
#: one part's (uid -> content_hash), by its root, from `part_records`
_part_hashes_cache = _cache("possession parts")
#: one part's possession, by the accepted rows it was made of (`part_possession`):
#: the embed stage asks it once a document, documents come part by part
_part_views = _cache("possession part views")
#: a part's Possession held, a uid (measured: 529-680 B; on the side of caution)
VIEW_BYTES_PER_UID = 700
#: ONE builder per cache entry (app/format/single_flight.py). 2026-11-08, #419 on
#: the node: with the snapshot shared, the embed pool's 65 threads piled up
#: one step on — 42 of them decoding the SAME part's records in
#: `part_records` on a `_part_hashes_cache` miss (py-spy at 8.3 GB; cgroup
#: OOM at 23.2 GB, 45 s after start, pubmed paused). The cache bound cannot
#: stop it: every thread builds before any of them puts. The bundle maps and
#: the part views are filled the same way, so they take the same flight.
_flights = single_flight.Group()


def _bundle_map(root: Path, name: str, codex, sid: str, bundle_id: str) -> dict[str, str] | None:
    from app.share import contribute
    d = contribute.bundle_dir(root, name, codex, sid, bundle_id)
    key = str(d)
    got = _bundle_maps.get(key)
    if got is not None:
        return got

    def load() -> dict[str, str] | None:
        hit = _bundle_maps.get(key)
        if hit is not None:
            return hit
        try:
            raw = (d / "possession.json").read_bytes()
            got = json.loads(raw)
        except (OSError, ValueError):
            return None                          # no files here: covers nothing
        if not isinstance(got, dict):
            return None
        return _bundle_maps.put(key, got, MAP_BYTES_PER_BYTE * len(raw))
    return _flights.do(("bundle", key), load)


def _key_bounds(first_id, last_id):
    """The uid-key range of a part's native ids (`contribute._uid_key`'s
    order, the one the coverage rows' uid range is compared in)."""
    from app.share import contribute
    if first_id is None or last_id is None:
        return None
    return contribute._uid_key(f"_:{first_id}"), contribute._uid_key(f"_:{last_id}")


def part_possession(root: Path, name: str, codex, con, slice_: str, bounds=None) -> "Possession":
    """`index`, for ONE part: the accepted bundles filed under `slice_` by
    this collection or a same-space predecessor, whose uid range meets
    `bounds` (uid keys, `_key_bounds`; a row without a range always does),
    and their possession — the same shape, the bundles listed in coverage
    rowid order as `index` lists them. Its `fileless` holds the slice's
    predecessor rows without files that meet `bounds`."""
    return _view_of(root, name, codex, *part_rows(root, name, codex, con, slice_, bounds))


def part_rows(root: Path, name: str, codex, con, slice_: str, bounds=None) -> tuple[list, str, tuple]:
    """The accepted rows `part_possession` is made of, the collection's own
    prefix, and the view's key — one indexed range query a prefix, no bundle
    read. A caller that memoises a count per part checks the key BEFORE the
    view is built (`covered`, `offered_by_part`): wikidata's part views
    together are far over the read cache, so each pass built every one of
    them again only to find its count unchanged (München's py-spy, main
    64771df7, 2026-12-11: `_part_view` 549 of 1,956 samples, 28 % of the
    worker's GIL, in the publish pass's `covered`)."""
    from app.share import contribute
    pre = prefixes(root, name, codex)
    own = pre[0]
    rows = []
    for p in pre:
        start = f"{p}{slice_}/"
        for rowid, bundle_id, shard, producer, first, last in con.execute(
                PART_ROWS_SQL, (start, start[:-1] + "0")):
            if bounds is not None and first and last and (
                    contribute._uid_key(last) < bounds[0] or contribute._uid_key(first) > bounds[1]):
                continue                         # holds nothing of this part's range
            rows.append((rowid, p, bundle_id, shard, producer, first, last))
    rows.sort()
    # the same accepted rows are the same possession: a bundle directory is
    # immutable and named by its id (09 §9.7), a row accepted is read whole
    view_key = (str(Path(root) / name), slice_, tuple((r[0], r[2]) for r in rows))
    return rows, own, view_key


def _view_of(root: Path, name: str, codex, rows: list, own: str, view_key) -> "Possession":
    """The part's possession for `part_rows`'s answer: from the read cache,
    or built by one caller at a time (`_part_view`)."""
    hit = _part_views.get(view_key)
    if hit is not None:
        return hit
    return _flights.do(("view", view_key), lambda: _part_view(root, name, codex, rows, own, view_key))


def _part_view(root: Path, name: str, codex, rows: list, own: str, view_key) -> "Possession":
    """`part_possession`'s build, for one caller at a time per view."""
    hit = _part_views.get(view_key)
    if hit is not None:
        return hit
    held: dict[str, set[str]] = {}
    bundles: dict[str, dict[str, list[str]]] = {}
    producers: dict[str, str] = {}
    fileless: dict[str, list[list[str]]] = {}
    shards: dict[str, str] = {}
    for _rowid, p, bundle_id, shard, producer, first, last in rows:
        sid = shard[len(p):]
        got = _bundle_map(root, name, codex, sid, bundle_id)
        if got is None:
            if p != own and first and last:
                fileless.setdefault(sid.rsplit("/", 1)[0], []).append([first, last, producer or ""])
            continue
        producers[bundle_id] = producer or ""
        shards[bundle_id] = sid
        for uid, h in got.items():
            held.setdefault(uid, set()).add(h)
            bundles.setdefault(uid, {}).setdefault(h, []).append(bundle_id)
    view = Possession({u: sorted(hs) for u, hs in held.items()}, bundles, producers, fileless, shards)
    view.rows_key = view_key
    return _part_views.put(view_key, view, VIEW_BYTES_PER_UID * max(1, len(view)))


def part_hashes(root: Path, name: str, snapshot, shard) -> dict[str, str]:
    """uid -> content_hash of one part's records (`part_records`), kept in
    the read cache by part root: documents come in part order."""
    key = str(shard.root)
    got = _part_hashes_cache.get(key)
    if got is not None:
        return got

    def load() -> dict[str, str]:
        hit = _part_hashes_cache.get(key)
        if hit is not None:
            return hit
        got = {u: h for u, h in part_records(root, name, snapshot, shard) if h}
        return _part_hashes_cache.put(key, got, 200 * max(1, len(got)))
    return _flights.do(("part", key), load)


def holding(root: Path, name: str, codex, con, uid: str, native_id) -> "tuple[Possession, str] | None":
    """The possession of the current part that holds `uid` (`part_possession`)
    and the record's content hash there, or None — not in the current
    snapshot, no snapshot. The part is found as a reader finds a record
    (`Snapshot.lookup_order`, the narrowest range first)."""
    snap = current_snapshot(root, name)
    if snap is None:
        return None
    order = (getattr(codex, "slicing", None) or {}).get("order", "bytes")
    for s in snap.lookup_order(str(native_id), order):
        h = part_hashes(root, name, snap, s).get(uid)
        if h is None:
            continue
        return part_possession(root, name, codex, con, s.slice, _key_bounds(s.first_id, s.last_id)), h
    return None


def part_records(root: Path, name: str, snapshot, shard, *, also: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    """(uid, content_hash) of a part's records, read once per part ROOT. A
    sister's list for the same root (`also`: her name) is the same list — the
    root is the part's content address — and is taken before the part is
    read (02 §2.7: sisters share what they can)."""
    from app.hold import land as landing
    leaf = f"{str(shard.root).split(':')[-1]}.json"
    p = _share_dir(root, name) / PARTS / leaf
    for q in (p, *(_share_dir(root, s) / PARTS / leaf for s in also)):
        try:
            got = [tuple(x) for x in json.loads(q.read_bytes())]
        except (OSError, ValueError):
            continue
        if q != p:
            try:
                _keep(p, got)             # hers from now on: a sister's forget does not take it
            except OSError:
                pass
        return got
    # STREAMED (2026-11-08): two fields a record are kept, so the part's
    # records are never all held at once — a wikipedia part decoded whole is
    # thousands of full texts, for each part asked while its file is missing
    got = [(r["uid"], r.get("content_hash")) for r in
           landing.records_for(Path(root), name, snapshot, f"{shard.slice}/{shard.n:05d}", None,
                               stream=True)]
    _keep(p, got)
    return got


def _keep(p: Path, got: list) -> None:
    """A part's list written at `p`. A temp file of its OWN
    (tempfile.mkstemp): the worker's round and a CLI `hold vectors show`
    fill the same missing entry at once, and one shared `.json.tmp` let the
    second rename find nothing — the exception sent `counting.view_kwargs`
    to its row-count fallback, 114,154 of 10.47 M covered for one call
    (Perugia, 2026-10-25)."""
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(got).encode())
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def explain_part(root: Path, name: str, codex, con, part: str, snapshot=None) -> dict[str, Any]:
    """Why a part counts what it counts — read-only, for a person: every
    accepted coverage row that could hold its records (this collection's
    and its predecessors', whatever the shard key, as `index` reads them),
    with the test each one passes or fails:
    - `counted`: its shard id carries a prefix `index` reads (`prefixes`);
    - `files`: its `possession.json` is under `bundle_dir`;
    - `uids`, `same_hash`: of this part's records, how many uids the bundle
      holds, and how many with the record's CURRENT content hash.
    Then the part's own figures: records, chunks, and what `covered` gives."""
    from app.share import contribute
    snapshot = snapshot or newest_snapshot(root, name)
    sl, n = part.rsplit("/", 1)
    shard = next(s for s in snapshot.shards if s.slice == sl and s.n == int(n))
    recs = part_records(root, name, snapshot, shard)
    want = dict(recs)
    pre = prefixes(root, name, codex)
    cids = {p.split("/", 1)[0] for p in pre}
    rows = []
    for bundle_id, sh, producer, accepted_at in con.execute(
            "SELECT bundle_id, shard, producer, accepted_at FROM coverage WHERE accepted_at IS NOT NULL"):
        if sh.split("/", 1)[0] not in cids:
            continue
        from app.share.coverage import slice_and_n
        sid = slice_and_n(sh)
        try:
            got = json.loads((contribute.bundle_dir(root, name, codex, sid, bundle_id)
                              / "possession.json").read_bytes())
            files = True
        except (OSError, ValueError):
            got, files = {}, False
        uids = [u for u in want if u in got]
        if not uids and (files or sid != part):
            continue                    # holds nothing of this part
        rows.append({"bundle_id": bundle_id, "shard": sh, "producer": producer, "accepted_at": accepted_at,
                     "counted": any(sh.startswith(p) for p in pre), "files": files, "uids": len(uids),
                     "same_hash": sum(1 for u in uids if got[u] == want[u])})
    ids = [u for u, _ in recs]
    chunks = 0
    for i in range(0, len(ids), 900):
        chunk_ids = ids[i:i + 900]
        chunks += con.execute(f"SELECT COALESCE(SUM(chunks), 0) FROM documents WHERE uid IN "
                              f"({','.join('?' * len(chunk_ids))})", chunk_ids).fetchone()[0]
    from app.share import coverage as cov
    return {"part": part, "records": len(recs), "chunks": int(chunks), "shard_chunks": int(shard.chunks),
            "covered": covered(root, name, codex, con, snapshot).get(cov.shard_id(codex, part)),
            "prefixes": pre, "bundles": sorted(rows, key=lambda r: (r["shard"], r["bundle_id"]))}


def covered_uids(held: dict[str, list[str]], records: Iterable[tuple[str, str]]) -> set[str]:
    """The records whose uid a held bundle holds with the same content hash."""
    return {u for u, h in records if h is not None and h in (held.get(u) or ())}


def covered(root: Path, name: str, codex, con, snapshot=None) -> dict[str, int]:
    """shard id -> chunks covered by possession, for EVERY part of the
    snapshot (0 included): what `coverage.shards_view` takes as `union`."""
    from app.share import coverage as cov
    snapshot = snapshot or newest_snapshot(root, name)
    # a round's view costs the fingerprint query alone while nothing changed
    memo_key = (str(Path(root) / name), _fingerprint_of(root, name, codex, con), snapshot.snapshot_id)
    if memo_key in _covered_memo:
        return _covered_memo[memo_key]
    out: dict[str, int] = {}
    parts = _parts_memo(_covered_parts, memo_key[0], snapshot.snapshot_id)
    for s in snapshot.shards:
        sid = cov.shard_id(codex, f"{s.slice}/{s.n:05d}")
        rows, own, rk = part_rows(root, name, codex, con, s.slice, _key_bounds(s.first_id, s.last_id))
        if not rows:
            out[sid] = 0            # no accepted row meets the part: no bundle, no record read
            continue
        # PER PART (München, 2026-12-09: every accepted bundle moved the
        # fingerprint, and the pass read all 4,009 of wikidata's uid lists
        # again, ~45 % of the worker's GIL in each of two threads): a part
        # whose accepted rows are the ones counted before keeps its count —
        # judged on the rows alone, before its view is built (`part_rows`)
        hit = parts.get(str(s.root))
        if hit is not None and hit[0] == rk:
            out[sid] = hit[1]
            continue
        held = _view_of(root, name, codex, rows, own, rk)
        if not held:
            out[sid] = 0            # nothing held meets the part: no record read
            continue
        mine = covered_uids(held, part_records(root, name, snapshot, s))
        n = 0
        ids = sorted(mine)
        for i in range(0, len(ids), 900):
            part = ids[i:i + 900]
            n += con.execute(f"SELECT COALESCE(SUM(chunks), 0) FROM documents WHERE uid IN "
                             f"({','.join('?' * len(part))})", part).fetchone()[0]
        out[sid] = min(int(s.chunks), int(n))
        parts[str(s.root)] = (rk, out[sid])
    # ONE ENTRY PER COLLECTION, the newest (München's py-spy of the web,
    # 2026-11-29: the p2p:<collection> threads busy all the time, the web at
    # 44-109 % CPU idle). A `clear()` here kept one entry for the whole
    # process, so the collections whose cards count by possession (two
    # re-minted ones, each refreshed every 120 s) evicted each other and
    # every refresh re-read every part's records. A collection's stale entry
    # goes; another collection's stays.
    for k in [k for k in _covered_memo if k[0] == memo_key[0]]:
        del _covered_memo[k]
    _covered_memo[memo_key] = out
    return out


def covered_by_others(root: Path, name: str, codex, con, *, own_key: str) -> list[dict[str, Any]]:
    """This producer's accepted bundles of THIS collection whose every
    (uid, content_hash) is held by an accepted bundle that is not one of
    them — another producer's, or a same-space predecessor's of anyone: the
    copies the node's held path made after the parser-10 re-mint, every
    record already in a d913 bundle (2026-10-22). Candidates never cover one
    another, so withdrawing them all loses no coverage."""
    from app.share import contribute
    own_prefix = f"{codex.collection_id}/{codex.space_segment}/"
    holders: dict[tuple[str, str], int] = {}
    candidates: list[tuple[str, str, dict[str, str]]] = []
    for p in prefixes(root, name, codex):
        for bundle_id, shard, producer in con.execute(
                "SELECT bundle_id, shard, producer FROM coverage WHERE accepted_at IS NOT NULL "
                "AND shard >= ? AND shard < ?", (p, p[:-1] + "0")):
            sid = shard[len(p):]
            try:
                held = json.loads((contribute.bundle_dir(root, name, codex, sid, bundle_id)
                                   / "possession.json").read_bytes())
            except (OSError, ValueError):
                continue
            if p == own_prefix and producer == own_key:
                candidates.append((bundle_id, shard, held))
                continue
            for pair in held.items():
                holders[pair] = holders.get(pair, 0) + 1
    return [{"bundle_id": b, "shard": s, "uids": len(held)}
            for b, s, held in candidates if held and all(pair in holders for pair in held.items())]


#: (collection dir, fingerprint, snapshot) -> the predecessors' bundles per part, the last one
_offered_memo: dict[tuple[str, str, str], dict[str, list[str]]] = {}
#: collection dir -> (snapshot, {part root -> (its accepted rows, what it gave)}):
#: a part's records are fixed by its root and its possession by its accepted
#: rows, so a pass after a new bundle reads only the parts that bundle meets
_covered_parts: dict[str, tuple[str, dict]] = {}
_offered_parts: dict[str, tuple[str, dict]] = {}


def _parts_memo(store: dict, coll: str, snapshot_id: str) -> dict:
    """The collection's per-part memo for this snapshot (another snapshot's
    is dropped: its parts are not read again)."""
    got = store.get(coll)
    if got is None or got[0] != snapshot_id:
        got = store[coll] = (snapshot_id, {})
    return got[1]


def offered_by_part(root: Path, name: str, codex, con, snapshot=None) -> dict[str, list[str]]:
    """shard id of THIS collection's part -> the PREDECESSORS' accepted
    bundles held here whose possession holds one of its records with the
    record's current content_hash (a bundle spanning two re-cut parts is
    listed under both): what the digest's `coverage` offers for the part
    (09 §9.9), so a fetcher of this collection takes them, admitted by what
    they were computed from (03 §3.5). From the possession cache and the
    per-part uid files; memoised per fingerprint and snapshot."""
    from app.share import coverage as cov
    snapshot = snapshot or newest_snapshot(root, name)
    key = (str(Path(root) / name), _fingerprint_of(root, name, codex, con), snapshot.snapshot_id)
    if key in _offered_memo:
        return _offered_memo[key]
    own = f"{codex.collection_id}/{codex.space_segment}/"
    own_ids = {b for (b,) in con.execute(
        "SELECT bundle_id FROM coverage WHERE shard >= ? AND shard < ?", (own, own[:-1] + "0"))}
    out: dict[str, list[str]] = {}
    parts = _parts_memo(_offered_parts, key[0], snapshot.snapshot_id)
    for s in snapshot.shards:
        rows, own_p, rk = part_rows(root, name, codex, con, s.slice, _key_bounds(s.first_id, s.last_id))
        if not rows:
            continue                # no accepted row meets the part: no bundle, no record read
        # every bundle holding one of the part's records as it is — exact for
        # the same accepted rows, judged before the view is built
        # (`part_rows`); this collection's own are taken out below, as they
        # are now
        hit = parts.get(str(s.root))
        every = hit[1] if hit is not None and hit[0] == rk else None
        if every is None:
            held = _view_of(root, name, codex, rows, own_p, rk)
            if not getattr(held, "bundles", None):
                continue            # no bundle meets the part: no record read
            got: set[str] = set()
            for u, h in part_records(root, name, snapshot, s):
                got.update((held.bundles.get(u) or {}).get(h, ()))
            every = frozenset(got)
            parts[str(s.root)] = (rk, every)
        ids = every - own_ids
        if ids:
            out[cov.shard_id(codex, f"{s.slice}/{s.n:05d}")] = sorted(ids)
    # ONE ENTRY PER COLLECTION, as `covered` keeps: a `clear()` here let two
    # collections evict each other, and each pass read every part again
    for k in [k for k in _offered_memo if k[0] == key[0]]:
        del _offered_memo[k]
    _offered_memo[key] = out
    return out


# ---- the embed stage's reuse: a record held in a bundle FILE is not embedded ----

#: (collection dir, snapshot id) -> uid -> the record's content_hash, the last one
_hash_memo: dict[tuple[str, str], dict[str, str]] = {}


def record_hashes(root: Path, name: str) -> dict[str, str]:
    """uid -> content_hash of the CURRENT snapshot's records — the hash
    possession is judged by (`covered`, `offered_by_part`), read from the
    per-part files those already keep (`part_records`), once per snapshot
    in this process. Perugia, 2026-10-23: the manifest's `content_hash`
    column was NULL on all 79,659 rows there, so a lookup by it matched
    nothing and 921 chunks a node bundle held for fi/00008 were embedded."""
    try:
        snap = newest_snapshot(root, name)
    except Exception:   # noqa: BLE001 — no SHARD here: nothing is known
        return {}
    if snap is None:
        return {}
    key = (str(Path(root) / name), snap.snapshot_id)
    hit = _hash_memo.get(key)
    if hit is not None:
        return hit
    out: dict[str, str] = {}
    for s in snap.shards:
        for u, h in part_records(root, name, snap, s):
            if h:
                out[u] = h
    _hash_memo.clear()
    _hash_memo[key] = out
    return out

#: (uid, hash) lists of the last parts read, by part root (documents come in
#: part order, so a part is read once for its documents)
_part_memo: dict[str, dict[str, str]] = {}
_PART_KEEP = 4


def newest_snapshot(root: Path, name: str):
    """`seed.latest_snapshot` for the passes over every part, from THE ONE
    SHARED LOAD (`current_snapshot`): one load per file identity, then a
    view. München's py-spy --gil (2026-12-09, 90a19d2): the stats-publisher
    at ~14 % of wall, ~12 % of it `snapshot._load_lazy` under
    `offered_by_part` ← the digest's `coverage_of`, reloading the newest
    snapshot from disk every beat. Where none is shared (no SHARD, no
    snapshot), `seed.latest_snapshot` answers, and raises, as before."""
    from app.hold import seed
    return current_snapshot(root, name) or seed.latest_snapshot(Path(root), name)


def current_snapshot(root: Path, name: str):
    """The collection's newest snapshot: THE ONE SHARED LOAD
    (`seeder.current_snapshot`, single-flight per file identity), never a
    load of this module's own. 2026-11-08: `holding` asked for it from every
    embed thread at once and this function loaded the file itself, with a
    memo but no lock, so 65 threads each loaded pubmed's 709 MB snapshot on
    a cold start (py-spy at 95 GB RSS: every ThreadPoolExecutor thread in
    snapshot._load_lazy ← seed.latest_snapshot ← here). None where the
    collection holds no SHARD or no snapshot."""
    from app.hold import collection as col
    from app.share import seeder
    try:
        return seeder.current_snapshot(col.shard_dir_of(Path(root), name))
    except Exception:   # noqa: BLE001 — no SHARD here: nothing is known
        return None


def record_hash_of(root: Path, name: str, held: "Possession", uid: str) -> str | None:
    """The record's content hash in the current snapshot, read from the
    parts the bundles holding it name — one part's (uid, hash) list, never
    the whole collection's (`record_hashes`: 40 M entries on pubmed, built
    by each of the embed stage's threads at once; the worker grew to 46 GB
    and was OOM-killed, München 2026-10-30). None where none of those parts
    still holds it: the record is then embedded, as on any doubt."""
    wanted = {held.shards.get(b) for bs in (held.bundles.get(uid) or {}).values() for b in bs}
    wanted.discard(None)
    if not wanted:
        return None
    snap = current_snapshot(root, name)
    if snap is None:
        return None
    for s in snap.shards:
        if f"{s.slice}/{s.n:05d}" not in wanted:
            continue
        key = str(s.root)
        got = _part_memo.get(key)
        if got is None:
            got = {u: h for u, h in part_records(root, name, snap, s) if h}
            while len(_part_memo) >= _PART_KEEP:
                _part_memo.pop(next(iter(_part_memo)))
            _part_memo[key] = got
        if uid in got:
            return got[uid]
    return None


class _BundleVectors:
    """chunk_id -> vector of one bundle, kept as its Arrow column.

    A vector becomes a Python list only when it is asked for
    (`Array[i].as_py()`, the same element `to_pylist` makes, so the values are
    the same floats). THE WHOLE BUNDLE AS LISTS HELD THE GIL FOR SECONDS
    (München's py-spy, 2026-12-24, worker pid 1090132): 3,707 of 5,226 GIL
    samples over 120 s were here, 3,556 of them at `to_pylist()` of the vector
    column (rows x dim Python floats in one C call), and 151 at the eviction
    that freed them. Every thread of the worker stood still meanwhile; the
    card record lost ~40 % of its seconds in 6 s holes, and the other streams
    could not submit to the encoder. A document asks a few of its chunks; the
    rest of the bundle never needs to be Python objects.

    Standard: Arrow's own columnar access, one row at a time. The whole
    alternative, `to_numpy` of a fixed-size list, would give numpy floats
    where the writer has always been given Python lists."""

    __slots__ = ("_index", "_vectors")

    def __init__(self, ids: list, vectors) -> None:
        # the last row of a chunk_id wins, as `dict(zip(ids, vecs))` did
        self._index = {cid: i for i, cid in enumerate(ids)}
        self._vectors = vectors

    def get(self, cid, default=None):
        i = self._index.get(cid)
        return default if i is None else self._vectors[i].as_py()

    def __len__(self) -> int:
        return len(self._index)

    def __contains__(self, cid) -> bool:
        return cid in self._index


#: the vectors of the last bundles read, by bundle id (documents come part by
#: part, so a part's bundle is read once for its documents, not once each)
_vectors_cache: dict[str, "_BundleVectors"] = {}
_VECTORS_KEEP = 2
_vectors_lock = threading.Lock()


def _bundle_vectors(root: Path, name: str, codex, shard: str, bundle_id: str) -> "_BundleVectors | None":
    """chunk_id -> vector of one held bundle (challenge rows left out);
    None when its files do not read."""
    hit = _vectors_cache.get(bundle_id)
    if hit is not None:
        return hit
    # one reader a bundle (`_flights`): every embed thread asks the bundle of
    # the part it is in, and each read is the bundle's vectors as lists
    return _flights.do(("vectors", bundle_id),
                       lambda: _read_bundle_vectors(root, name, codex, shard, bundle_id))


def _read_bundle_vectors(root: Path, name: str, codex, shard: str, bundle_id: str) -> "_BundleVectors | None":
    hit = _vectors_cache.get(bundle_id)
    if hit is not None:
        return hit
    from app.share import contribute
    try:
        import pyarrow.parquet as pq
        d = contribute.bundle_dir(root, name, codex, shard, bundle_id)
        header = json.loads((d / "header.json").read_bytes())
        n = int((header.get("challenge") or {}).get("n") or 0)
        t = pq.read_table(d / "vectors.parquet", columns=["chunk_id", "vector"])
        ids = t.column("chunk_id").slice(n).to_pylist()
        vecs = t.column("vector").slice(n).combine_chunks()
    except Exception:   # noqa: BLE001 — not here, or not a bundle: nothing reused from it
        return None
    got = _BundleVectors(ids, vecs)
    with _vectors_lock:                  # two bundles' readers evict at once
        while len(_vectors_cache) >= _VECTORS_KEEP:
            _vectors_cache.pop(next(iter(_vectors_cache)))
        _vectors_cache[bundle_id] = got
    return got


def held_vectors(root: Path, name: str, codex, con, uid: str, content_hash: str | None,
                 chunk_ids: Sequence[str], held: "Possession | None" = None) -> dict[str, Any]:
    """chunk_id -> vector, from an accepted bundle held here that holds
    `uid` with this `content_hash` — the record as it is now — for those of
    `chunk_ids` it carries; {} when none does (Perugia, 2026-10-23: 12,921
    chunks the node's predecessor bundles held were embedded again, because
    the embed stage asked only its vector table, and those vectors live in
    the bundle files). The bundle was judged by the ladder when it was
    accepted (03 §3.5: admissible by what it was computed from); chunking is
    a pure function of the record (invariant 3), so the same record gives
    the same chunk ids and texts."""
    if not content_hash:
        return {}
    if held is None:
        found = holding(root, name, codex, con, uid, str(uid).rsplit(":", 1)[-1])
        if found is None:
            return {}
        held = found[0]
    if content_hash not in (held.get(uid) or ()):
        return {}
    wanted = set(chunk_ids)
    out: dict[str, Any] = {}
    for b in (held.bundles.get(uid) or {}).get(content_hash, ()):
        shard = held.shards.get(b)
        vecs = _bundle_vectors(root, name, codex, shard, b) if shard else None
        if not vecs:
            continue
        for cid in wanted - set(out):
            v = vecs.get(cid)
            if v is not None:
                out[cid] = v
        if len(out) == len(wanted):
            break
    return out
