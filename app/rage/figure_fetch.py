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
  process's one client for that origin (app/rage/origin_client.py), streamed
  and every chunk drawn from the transfer manager's budget (invariant 5), no
  picture read past `MAX_BYTES`;
- AT THE ENDPOINT'S PACE, SHARED WITH THE NOTICES (Architecture's review of
  #1324, B1: unpaced, a stub origin was asked ~580 a second, and a 403 to
  each of 200 pictures asked all 200): the picture's host is its spec's
  endpoint key, so the transfer manager's AIMD rate and cool-down the
  notice pass keeps (`manager.rate_of`, `manager.pace`, `cooled_for`) bind
  this pass too. A cooled endpoint is asked nothing; a status the spec
  declares a refusal (`refusal_statuses`: the Louvre's 403, 429) goes
  through the engine's own `_refused` — the host cools for every pass,
  AIMD halves — and the pass ends deferred (exit 3);
- an unreachable origin or a 5xx is a DEFERRAL, never a picture's failure,
  honouring `Retry-After` (RFC 9110 §10.2.3, seconds or an HTTP-date);
  after `DEFERRALS` in a row the pass ends deferred (exit 3);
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

A held picture no record names any more, or no longer admits (its credit
changed, its work no longer shown out of copyright), is counted in the
report with its bytes and kept: removing it is the operator's word.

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
import json
import os
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

import httpx

from app.acquire.claim import AcquisitionBusy

#: the statuses that say the origin does not serve a picture
GONE = (404, 410)
#: the statuses that say "not now" (RFC 9110 §15.6.4, RFC 6585 §4)
DEFER = (429, 503)
#: deferrals in a row that end the pass, deferred
DEFERRALS = 3
#: the longest Retry-After honoured within a pass; longer ends it, deferred
RETRY_AFTER_MAX_S = 300.0
#: the wait before a picture is asked again after an unreachable origin or a
#: 5xx without Retry-After
RETRY_S = 5.0
#: the slowest pace: one request a second where nothing else declares one
FLOOR_S = 1.0
#: the most bytes one picture is read to (the Louvre's `large` measured
#: 0.19 MB; Architecture, 2026-12-11)
MAX_BYTES = 16 << 20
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
    #: the pass's bound was reached: it yields, its cursor kept, to resume
    yielded: bool = False
    #: held pictures no record names any more, or no longer admitted, and
    #: their bytes: counted, never deleted here (the operator's word, with its size)
    unnamed: int = 0
    unnamed_bytes: int = 0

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
    #: (shard, record) of the record naming it, in the snapshot's order: the cursor
    pos: tuple[int, int] = (0, 0)


#: THE PASS'S CURSOR (Architecture's condition (a) for 4c): the snapshot the
#: last pass walked (its hash), whether it walked it to the end, and where a
#: pass that did not stopped — so a pass runs only on a new snapshot or an
#: unfinished walk, and resumes where the last one stopped
PASS = "pass.json"


def read_pass(root: Path, name: str) -> dict | None:
    from app.rage import origin_figures as of
    try:
        got = json.loads((of.store_dir(root, name) / PASS).read_text(encoding="utf-8"))
        return got if isinstance(got, dict) else None
    except (OSError, ValueError):
        return None


def write_pass(root: Path, name: str, state: dict) -> None:
    from app.rage import origin_figures as of
    import tempfile
    d = of.store_dir(root, name)
    d.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".pass.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(state, sort_keys=True))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, d / PASS)            # whole or absent (invariant 2)
        from app.text_index import _fsync_dir
        _fsync_dir(d)                        # ...and the rename itself survives a power cut (N2)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def due(root: Path, name: str) -> bool:
    """Whether a picture pass has anything to walk: a snapshot it has not
    walked to the end. The snapshot from the shared load (`seeder.
    cached_snapshot`: loaded once while its file stays the same) and one small
    JSON — what the worker asks after each notice pass, never in the round
    loop (Architecture's condition (g) for 4c)."""
    from app.hold import collection as col
    from app.share import seeder
    snapshot = seeder.cached_snapshot(col.shard_dir_of(root, name))
    if snapshot is None:
        return False
    last = read_pass(root, name)
    return last is None or last.get("snapshot") != snapshot.hash or not last.get("complete")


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


def records(shard_tree: Path, snapshot, start: tuple[int, int] = (0, 0)
            ) -> Iterator[tuple[tuple[int, int], dict[str, Any]]]:
    """Every record of the snapshot's shards this node holds, shard by shard,
    with its (shard, record) place, from `start` on."""
    from app.hold import shard as shard_mod
    from app.pack import records as pack_records
    for i, s in enumerate(snapshot.shards):
        if i < start[0]:
            continue
        path = Path(shard_tree) / shard_mod.shard_path(s.slice, s.n)
        if not path.is_file():
            continue
        for j, rec in enumerate(pack_records.iter_records(path)):
            if i == start[0] and j < start[1]:
                continue
            yield (i, j), rec


def wanted(plugin, recs, root: Path, name: str, result: Result, *, whole: bool = True
           ) -> Iterator[Wanted]:
    """The admitted pictures this node does not hold under its record's
    current `origin_hash`, and has not refused under it. `whole`: the walk
    starts at the snapshot's first record, so what it never meets is counted
    (`unnamed`); a resumed walk counts nothing it did not see.

    ONE PICTURE AT A TIME (Architecture's B2 on 4c): each picture is one
    primary-key lookup in the ledger (`origin_figures.Reader`); nothing grows
    with the ledger or the walk in memory — a URL two records name is looked
    up twice, and held the second time."""
    from app.rage import origin_figures as of
    with of.Reader(root, name) as ledger:
        result.held_before = ledger.count()
        for pos, rec in recs:
            lastmod = rec.get("origin_hash")
            for p in dict.fromkeys(of.origin_list(plugin, rec)):
                if not p.admitted:
                    result.not_admitted += 1
                    continue
                if whole:
                    ledger.named(p.url)
                h = ledger.held(p.url)
                if h is not None and h.lastmod == lastmod:
                    result.already += 1
                    continue
                r = ledger.refused(p.url)
                if r is not None and r[1] == lastmod:
                    result.refused[r[0]] = result.refused.get(r[0], 0) + 1
                    continue
                yield Wanted(p.url, lastmod, pos)
        # the walk ended: what is held and no record names, or names admitted
        if whole:
            result.unnamed, result.unnamed_bytes = ledger.unnamed()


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


def _retry_after(r: httpx.Response) -> float | None:
    """Retry-After in seconds (RFC 9110 §10.2.3: delay-seconds or an
    HTTP-date), or None where the origin gave none we read."""
    ra = str(r.headers.get("Retry-After") or "").strip()
    if not ra:
        return None
    if ra.isdigit():
        return float(ra)
    try:
        from email.utils import parsedate_to_datetime
        from datetime import datetime, timezone
        return max(0.0, (parsedate_to_datetime(ra) - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def origin_of(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower()


def _endpoint(spec, key: str):
    """The spec's endpoint that serves `key`'s origin, or one made for it."""
    from app.acquire.spec import Endpoint, Transport
    for ep in getattr(spec, "endpoints", ()) or ():
        if origin_of(ep.url) == key:
            return ep
    return Endpoint(transport=Transport.HTTPS, url=key)


def _waiter(stop) -> Callable[[float], Any]:
    """A wait a stop ends: the event's own `wait`, or for a stop that is only
    `is_set()` (the worker's `_AnyStop`) a sleep in short steps."""
    if hasattr(stop, "wait"):
        return stop.wait

    def wait(seconds: float) -> None:
        end = time.monotonic() + float(seconds)
        while not stop.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.5, left))
    return wait


def _paced(manager, key: str, spec, stop: threading.Event, sleep) -> str | None:
    """Wait the endpoint's pace — the AIMD interval the notice pass keeps
    (`manager.rate_of`), its spec's `min_interval_s` otherwise — stop-aware.
    "stopped", "cooling …" (the endpoint cools after the origin refused us:
    nothing is asked), or None: start now."""
    while True:
        if stop.is_set():
            return "stopped"
        left = manager.cooled_for(key)
        if left > 0:
            return f"{key} cools down after the origin refused us: not asked for {left:.0f} s"
        ctl = manager.rate_of(key, spec) if spec is not None else None
        interval = ctl.interval_s() if ctl is not None else \
            getattr(getattr(spec, "etiquette", None), "min_interval_s", None)
        # an origin whose spec declares no pace (or no spec at all) is still
        # paced at FLOOR_S (Architecture's nit on 7e2d0ecc); a declared pace,
        # AIMD's included, is the pace however high it climbs
        wait = manager.pace(key, interval if interval else FLOOR_S)
        if wait <= 0:
            return None
        (sleep or _waiter(stop))(wait)                    # a stop wakes the wait


class _Answer:
    """An origin's answer, the body read within `MAX_BYTES`, each chunk drawn
    from the budget as it arrives (invariant 5)."""

    def __init__(self, status: int, headers, body: bytes | None) -> None:
        self.status_code, self.headers, self.content = status, headers, body


def _ask(client, url: str) -> _Answer:
    from app.acquire import budget
    with client.stream("GET", url, timeout=HTTP_TIMEOUT_S) as r:
        if r.status_code != 200:
            return _Answer(r.status_code, r.headers, None)
        buf = bytearray()
        for chunk in r.iter_bytes():
            budget.acquire_bytes(len(chunk))
            buf += chunk
            if len(buf) > MAX_BYTES:
                return _Answer(r.status_code, r.headers, None)     # over the cap: not read further
        return _Answer(r.status_code, r.headers, bytes(buf))


def fetch(collection, codex, *, root: Path, plugin, stop: threading.Event | None = None,
          client_for: Callable[[str], Any] | None = None, sleep: Callable[[float], Any] | None = None,
          say: Callable[[str], None] = lambda m: print(m, file=sys.stderr),
          dry_run: bool = False, spec=None, manager=None, bound_s: float | None = None,
          clock: Callable[[], float] = time.monotonic) -> Result:
    """One pass over the collection's records (module docstring), resumed
    from the cursor a pass over the same snapshot left (`PASS`)."""
    from app.acquire.specs import ACQUIRE_REGISTRY
    from app.hold import collection as col
    from app.share import seeder
    from app.transfer.manager import get_manager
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
    spec = spec if spec is not None else ACQUIRE_REGISTRY.get(getattr(collection, "plugin", None) or "")
    manager = manager if manager is not None else get_manager()
    statuses = tuple(getattr(getattr(spec, "etiquette", None), "refusal_statuses", ()) or ())
    max_side = getattr(plugin, "origin_figures_max_side", None)
    stop = stop or threading.Event()
    result = Result()
    if dry_run:
        return _dry_run(plugin, shard_tree, snapshot, root, name, result, say)
    # ONE WRITER (Architecture's B2 on 4c): `hold records fetch --figures`, in
    # its own process, and the worker's slice both write the ledger and move
    # the cursor. Both take the collection's ACQUISITION CLAIM (app/acquire/
    # claim.py, the flock the notice pass takes), held from the cursor's read
    # to its write; the one that finds it held defers and says so
    try:
        with claim(collection, spec) as renew:
            _pass(plugin, shard_tree, snapshot, root, name, collection, spec, manager, statuses,
                  max_side, stop, sleep, say, client_for, result, bound_s, clock, renew)
    except AcquisitionBusy as e:
        result.deferred = (f"another fetch of {name} is running (its notices, or a picture pass in "
                           f"another process); the pictures wait for it to end — {e}")[:400]
        say(f"{name}: {result.deferred}")
    return result


def _dry_run(plugin, shard_tree, snapshot, root, name, result, say) -> Result:
    last = read_pass(root, name)
    start = (0, 0)
    if last is not None and last.get("snapshot") == snapshot.hash and not last.get("complete"):
        start = (int(last.get("shard", 0)), int(last.get("record", 0)))
    n = sum(1 for _ in wanted(plugin, records(shard_tree, snapshot, start), root, name, result,
                              whole=start == (0, 0)))
    say(f"{name}: {n} picture(s) to fetch, {result.already} held, {result.not_admitted} not admitted, "
        f"{sum(result.refused.values())} refused before")
    return result


@contextmanager
def claim(collection, spec):
    """The collection's acquisition claim (app/acquire/claim.py), yielding a
    `renew()` that keeps its row fresh while the pass walks."""
    from app import db
    from app.acquire import claim as claim_mod
    source_id = getattr(spec, "source_id", None) or collection.name
    con = db.connect(collection)
    try:
        with claim_mod.acquisition_claim(con, source_id):
            last = [time.time()]

            def renew() -> None:
                last[0] = claim_mod.refresh_claim(con, source_id, last[0])
            yield renew
    finally:
        con.close()


def _pass(plugin, shard_tree, snapshot, root, name, collection, spec, manager, statuses, max_side,
          stop, sleep, say, client_for, result, bound_s, clock, renew) -> None:
    last = read_pass(root, name)
    start = (0, 0)
    if last is not None and last.get("snapshot") == snapshot.hash and not last.get("complete"):
        start = (int(last.get("shard", 0)), int(last.get("record", 0)))
    todo = wanted(plugin, records(shard_tree, snapshot, start), root, name, result, whole=start == (0, 0))
    at = [start]
    until = None if bound_s is None else clock() + float(bound_s)
    try:
        _walk(_renewing(todo, renew), at, name, root, collection, spec, manager, statuses, max_side,
              stop, sleep, say, client_for, result, until, clock)
    finally:
        # the cursor, whatever ended the pass (a crash included): the record
        # in flight is walked again, its held pictures asking nothing — so
        # it never stands past a picture whose ledger row is not committed
        done = not (result.stopped or result.deferred or result.yielded) and sys.exc_info()[0] is None
        write_pass(root, name, {"snapshot": snapshot.hash, "complete": done, "shard": at[0][0],
                                "record": at[0][1], "at": int(time.time())})


def _renewing(todo, renew):
    for w in todo:
        renew()                  # the claim's row kept fresh (one write a minute at most)
        yield w


def _walk(todo, at, name, root, collection, spec, manager, statuses, max_side, stop, sleep, say,
          client_for, result: Result, until: float | None = None, clock=time.monotonic) -> None:
    from app.acquire import engine
    from app.acquire.spec import RemoteFile, TransportError
    in_a_row = 0
    for w in todo:
        at[0] = w.pos
        if until is not None and clock() >= until:
            # A BOUNDED SLICE (Architecture's condition (e) for 4c): a ~1 M
            # picture walk is days at the notices' pace; it yields, its cursor
            # kept, so it never holds the notices' own re-asks behind it
            result.yielded = True
            return
        key = origin_of(w.url)
        while True:
            held = _paced(manager, key, spec, stop, sleep)
            if held == "stopped":
                result.stopped = True
                return
            if held is not None:
                result.deferred = held
                return
            try:
                r = _ask(client_for(w.url), w.url)
            except httpx.TransportError as e:
                # the origin unreachable: a deferral, never the picture's failure
                in_a_row += 1
                if in_a_row >= DEFERRALS:
                    result.deferred = f"{key} unreachable: {type(e).__name__}: {e}"[:300]
                    return
                (sleep or _waiter(stop))(RETRY_S)
                continue
            if r.status_code in statuses:
                # THE ORIGIN REFUSED US (spec.RateLimit.refusal_statuses): the
                # engine's own handling — the endpoint cooled for every pass,
                # AIMD halved — and this pass ends, deferred
                err = TransportError(f"{w.url}: the origin answered {r.status_code}")
                err.retry_after_s = _retry_after(r)        # type: ignore[attr-defined]
                engine._refused(_endpoint(spec, key), RemoteFile(rel_path=w.url, remote=w.url), spec,
                                manager, key, r.status_code, err, collection)
                result.deferred = f"the origin refused us ({r.status_code}); {key} cools down"
                return
            if r.status_code in DEFER or r.status_code >= 500:
                in_a_row += 1
                wait = _retry_after(r)
                wait = RETRY_S if wait is None else wait
                if in_a_row >= DEFERRALS or wait > RETRY_AFTER_MAX_S:
                    result.deferred = f"the origin answered {r.status_code}, Retry-After {wait:.0f} s"
                    return
                (sleep or _waiter(stop))(wait)
                continue
            in_a_row = 0
            if r.status_code in GONE:
                _refuse(root, name, w, f"not served ({r.status_code})", result)
            elif r.status_code != 200:
                result.failed += 1
                say(f"{name}: {w.url}: {r.status_code}")
            elif r.content is None:
                _refuse(root, name, w, f"over {MAX_BYTES:,} bytes", result)
            else:
                _land(root, name, w, r, max_side, result)
            break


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
            " — its time slice is spent; resumed where it stopped" if result.yielded else
            f" — deferred: {result.deferred}; re-run later" if result.deferred else "")
    unnamed = (f"; {result.unnamed} held picture(s) no record names or admits any more "
               f"({result.unnamed_bytes:,} bytes), kept until the operator removes them"
               if result.unnamed else "")
    return (f"{name}: fetched={result.fetched} ({result.bytes:,} bytes) held={result.already} "
            f"not-admitted={result.not_admitted} failed={result.failed} refused: {refused}{unnamed}{tail}")
