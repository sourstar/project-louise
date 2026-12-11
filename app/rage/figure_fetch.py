"""`hold records fetch <collection> --figures`: the ORIGIN-ONLY pictures a
node holds for itself (04 §4.4, docs/notes/origin-only-content.md §3;
operator, 2026-12-11: "Any node can download from the source the missing
contents (grow profile, not downloaded by default)").

RAGE's, not a plugin's: what every origin-only collection does with its
pictures is the same walk. Over the records of the collection's own SHARDs
(the latest snapshot this node holds), each record's pictures as its plugin
reads them (`origin_figures`, THE list `figures_of` joins), and for each
ADMITTED one this node does not hold yet:

- asked of the origin itself, ONE REQUEST AT A TIME (§3), through the
  process's one client for that origin (app/rage/origin_client.py), every
  byte drawn from the transfer manager's budget (invariant 5);
- a 429 or 503 is a DEFERRAL honouring `Retry-After` (RFC 9110 §10.2.3),
  never an error written to a record; after `DEFERRALS` in a row the pass
  ends deferred (exit 3, as `records fetch`);
- what lands is stored by its sha256 with its ledger row (`origin_figures.
  record`): whole or absent (invariant 2);
- a picture the origin does not serve (404, 410), one that is not a picture,
  or one over the plugin's `origin_figures_max_side` (the Louvre's CGU: the
  site's "moyenne définition", ≤ 1500 px; Architecture, 2026-12-11) is
  REFUSED: recorded with why, never stored, not asked again while its
  record is the same.

WHEN TO LOOK AGAIN is the record's own `origin_hash` (09 §9.5), the hash of
the origin unit the record was parsed from, kept as the ledger's `lastmod`:
a held picture is asked again only when the notice naming it changed;
WHETHER IT CHANGED is its sha256 (CLAUDE.md, "a file's change is judged by
its content"). A picture whose URL changes is a new picture.

NOTHING IS FETCHED for a collection that is not origin-only (exit 2), whose
terms are not acknowledged (invariant 9, exit 2), or that is offline —
shelved or boxed (07 §7.8, exit 2): its folder is in the archive, and its
pictures come back with it.

Standardised alternative, not adopted: HTTP caching's conditional request
(RFC 9110 §13.1, If-None-Match) per picture. The Louvre's media cache sends
validators, so a held picture could be asked with its ETag instead of
waiting for its notice to move; it would pay if pictures were replaced
under one URL while their notices stayed the same, which nothing measured
shows.
"""
from __future__ import annotations

import io
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx

#: the statuses that say the origin does not serve a picture
GONE = (404, 410)
#: the statuses that say "not now" (RFC 9110 §15.6.4, RFC 6585 §4)
DEFER = (429, 503)
#: deferrals in a row that end the pass, deferred
DEFERRALS = 3
#: the longest Retry-After honoured within a pass; longer ends it, deferred
RETRY_AFTER_MAX_S = 300.0
HTTP_TIMEOUT_S = 120
#: the media types a picture may be stored as
PICTURE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif", "image/tiff")


class FigureFetchRefused(Exception):
    """The pass cannot run for this collection at all (exit 2)."""


@dataclass
class Result:
    held_before: int = 0
    fetched: int = 0
    bytes: int = 0
    refused: dict[str, int] = field(default_factory=dict)
    not_admitted: int = 0
    already: int = 0
    deferred: str | None = None
    stopped: bool = False
    failed: int = 0

    def exit_code(self) -> int:
        if self.stopped:
            return 130
        if self.deferred:
            return 3
        return 1 if self.failed else 0


@dataclass(frozen=True)
class Wanted:
    url: str
    lastmod: str | None


def refusal(collection, codex) -> str | None:
    """Why no picture of this collection is fetched here, or None."""
    from app import collections as collections_mod, licensing
    from app.rage import origin_only
    if not origin_only.from_origin(codex):
        return (f"{collection.name}: its figures are not origin-only (09 §9.3 `license.origin_only`): "
                f"they travel in its SHARDs, `hold records fetch` takes the records")
    if collections_mod.is_offline_collection(collection):
        return (f"{collection.name} is offline (shelved or boxed, 07 §7.8): nothing is fetched for it; "
                f"its pictures come back with its folder")
    if licensing.state_for(collection) == licensing.MISSING:
        return f"{collection.name}: its terms are not acknowledged (invariant 9): louise hold collection ack {collection.name}"
    return None


def records(shard_tree: Path, snapshot) -> Iterator[dict[str, Any]]:
    """Every record of the snapshot's shards this node holds, shard by shard."""
    from app.hold import shard as shard_mod
    from app.pack import records as pack_records
    for s in snapshot.shards:
        path = Path(shard_tree) / shard_mod.shard_path(s.slice, s.n)
        if path.is_file():
            yield from pack_records.iter_records(path)


def wanted(plugin, recs, root: Path, name: str, result: Result) -> Iterator[Wanted]:
    """The admitted pictures this node does not hold under its record's
    current `origin_hash`, and has not refused under it, each once."""
    from app.rage import origin_figures as of
    held = of.held(root, name)
    refused = of.refused(root, name)
    result.held_before = len(held)
    seen: set[str] = set()
    for rec in recs:
        lastmod = rec.get("origin_hash")
        for p in of.origin_list(plugin, rec):
            if p.url in seen:
                continue
            seen.add(p.url)
            if not p.admitted:
                result.not_admitted += 1
                continue
            h = held.get(p.url)
            if h is not None and h.lastmod == lastmod:
                result.already += 1
                continue
            r = refused.get(p.url)
            if r is not None and r[1] == lastmod:
                result.refused[r[0]] = result.refused.get(r[0], 0) + 1
                continue
            yield Wanted(p.url, lastmod)


def size_of(data: bytes) -> tuple[int, int] | None:
    """A picture's (width, height) from its header (Pillow reads the header
    alone, `Image.open` is lazy), or None where it is no picture Pillow
    reads."""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            return im.size
    except Exception:   # noqa: BLE001 — any undecodable header is "not a picture"
        return None


def _retry_after(r: httpx.Response) -> float:
    ra = str(r.headers.get("Retry-After") or "").strip()
    return float(ra) if ra.isdigit() else 30.0


def fetch(collection, codex, *, root: Path, plugin, stop: threading.Event | None = None,
          client_for: Callable[[str], Any] | None = None, sleep: Callable[[float], Any] | None = None,
          say: Callable[[str], None] = lambda m: print(m, file=sys.stderr),
          dry_run: bool = False) -> Result:
    """One pass over the collection's records (module docstring)."""
    from app.acquire import budget
    from app.hold import collection as col
    from app.rage import origin_figures as of
    from app.share import seeder
    why = refusal(collection, codex)
    if why:
        raise FigureFetchRefused(why)
    name = collection.name
    shard_tree = col.shard_dir_of(root, name)
    snapshot = seeder.current_snapshot(shard_tree)
    if snapshot is None:
        raise FigureFetchRefused(f"{name}: no snapshot held yet: its records come first "
                                 f"(`hold records build {name}`), then their pictures")
    if client_for is None:
        from app.rage import origin_client
        client_for = origin_client.client_for
    max_side = getattr(plugin, "origin_figures_max_side", None)
    stop = stop or threading.Event()
    result = Result()
    todo = wanted(plugin, records(shard_tree, snapshot), root, name, result)
    if dry_run:
        n = sum(1 for _ in todo)
        say(f"{name}: {n} picture(s) to fetch, {result.already} held, {result.not_admitted} not admitted, "
            f"{sum(result.refused.values())} refused before")
        return result
    in_a_row = 0
    for w in todo:
        while True:
            if stop.is_set():
                result.stopped = True
                return result
            try:
                r = client_for(w.url).get(w.url, timeout=HTTP_TIMEOUT_S)
            except httpx.TransportError as e:
                result.failed += 1
                say(f"{name}: {w.url}: {type(e).__name__}: {e}")
                break
            budget.acquire_bytes(len(r.content))
            if r.status_code in DEFER:
                in_a_row += 1
                wait = _retry_after(r)
                if in_a_row >= DEFERRALS or wait > RETRY_AFTER_MAX_S:
                    result.deferred = f"the origin answered {r.status_code}, Retry-After {wait:.0f} s"
                    return result
                (sleep or stop.wait)(wait)           # a stop wakes the wait
                continue
            in_a_row = 0
            if r.status_code in GONE:
                _refuse(root, name, w, f"not served ({r.status_code})", result)
            elif r.status_code != 200:
                result.failed += 1
                say(f"{name}: {w.url}: {r.status_code}")
            else:
                _land(root, name, w, r, max_side, result)
            break
    return result


def _refuse(root: Path, name: str, w: Wanted, why: str, result: Result) -> None:
    from app.rage import origin_figures as of
    of.refuse(root, name, w.url, why, lastmod=w.lastmod)
    result.refused[why] = result.refused.get(why, 0) + 1


def _land(root: Path, name: str, w: Wanted, r: httpx.Response, max_side: int | None,
          result: Result) -> None:
    from app.rage import origin_figures as of
    media = str(r.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    size = size_of(r.content)
    if media not in PICTURE_TYPES or size is None:
        _refuse(root, name, w, "not a picture", result)
        return
    if max_side is not None and max(size) > max_side:
        _refuse(root, name, w, f"over the site's medium size ({max(size)} px > {max_side})", result)
        return
    of.record(root, name, w.url, r.content, media, lastmod=w.lastmod)
    result.fetched += 1
    result.bytes += len(r.content)


def report(name: str, result: Result) -> str:
    refused = ", ".join(f"{n} {why}" for why, n in sorted(result.refused.items())) or "none"
    tail = (" — stopped; re-run to resume" if result.stopped else
            f" — deferred: {result.deferred}; re-run later" if result.deferred else "")
    return (f"{name}: fetched={result.fetched} ({result.bytes:,} bytes) held={result.already} "
            f"not-admitted={result.not_admitted} failed={result.failed} refused: {refused}{tail}")
