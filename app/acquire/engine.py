"""Generic acquisition engine — consumes an AcquisitionSpec + profile and
drives resumable, checksum-verified downloads through a pluggable transport.
See docs/notes/architecture-v2.md §5.1.

fetch() populates collection.corpus_dir; app/engines/discovery.py and every
CorpusSource stay completely untouched — once files land on disk, the
existing mtime/size -> hash gate does what it already does. Keeping fetch,
discover, and `documents` as three separable layers avoids re-opening the
CorpusSource Protocol, already stabilized across P0.1/P0.2/P0.3.
"""
import contextlib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import backoff as _backoff_defaults
from ..store import config
from ..store import db
from ..store import stats
from ..plugins.base import LicenseClass
from ..rage import ask_again
from ..rage import degraded as rage_degraded
from ..transfer import pool as transfer_pool
from ..transfer.bucket import Priority
from ..transfer.manager import Direction, get_manager
from . import checksum
from . import claim as claim_mod
from . import export_job
from . import mirrors
from . import fetch_settings
from . import transport_https
from . import updatefiles
from .transport_https import RangeUnsupported
from .spec import (AcquisitionPlan, AcquisitionSpec, ChecksumSource, DiskPreflightError,
                    Endpoint, Filter, HeldBack, LicenseAckRequiredError, RemoteFile, TransferAborted,
                    Refused, Transport, TransportError, Waiting, estimated_bytes_for,
                    resolve_profile)
from .transports import REGISTRY

_DRY_RUN_ASSUMED_RATE_BPS = 5_000_000   # ~5 MB/s — a named placeholder; P0.7 has real measurement
_DISK_HEADROOM = 1.1                     # refuse unless free space clears the estimate by 10%
# control-table key: what the origin's listing held at the start of the
# last acquisition pass (files/bytes for the fetched profile) — the honest
# denominator for the Library's fetched counter while a pass streams
LISTING_KEY = "acquire_listing"


def any_match(patterns) -> Callable[[str], bool]:
    """`lambda name: any(fnmatch.fnmatch(name, p) for p in patterns)`, as ONE
    compiled expression: each pattern through the standard library's own
    `fnmatch.translate` (what `fnmatch.fnmatch` compiles and caches), joined
    as alternatives. A listing asked every file against every pattern by
    name: 934 of the gutenberg listing thread's 4,251 GIL samples over ~800k
    files (München's py-spy, 2026-12-11 22:49Z). `fnmatch.fnmatch` first
    applies `os.path.normcase`, so this does too: the identity on POSIX,
    case-folding on Windows. No pattern matches nothing, as `any(())`."""
    pats = [os.path.normcase(p) for p in patterns]
    if not pats:
        return lambda name: False
    match = re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in pats)).match
    return lambda name: match(os.path.normcase(name)) is not None


def _apply_filters(files: list[RemoteFile], spec_filters: tuple[str, ...],
                    profile_filter: Filter) -> list[RemoteFile]:
    positive = [p for p in spec_filters if not p.startswith("!")]
    vetoed = any_match(p[1:] for p in spec_filters if p.startswith("!"))
    alternative = any_match(positive)
    includes = any_match(profile_filter.include)
    excludes = any_match(profile_filter.exclude)

    def _included(rel_path: str) -> bool:
        # Negative patterns veto (ALL must miss); positive patterns are
        # alternatives (ANY may match). The old all-must-match reading made
        # two positive patterns like ("*.xml.gz", "*.xml.gz.md5") mutually
        # exclusive and selected NOTHING — observed live on the first real
        # PubMed fetch (rsync sources never hit it: the mirror pre-filters).
        if vetoed(rel_path):
            return False
        if positive and not alternative(rel_path):
            return False
        return includes(rel_path) and not excludes(rel_path)

    # deterministic order: listing order is transport-dependent (FTP returns
    # arbitrary order), and sorting keeps a data file adjacent to its
    # checksum sidecar so size/count caps take coherent pairs
    out = sorted((f for f in files if _included(f.rel_path)),
                 key=lambda f: f.rel_path)
    if profile_filter.max_bytes is not None:
        kept, total = [], 0
        for f in out:
            size = f.size or 0
            if total + size > profile_filter.max_bytes:
                break
            kept.append(f)
            total += size
        out = kept
    if profile_filter.max_files is not None:
        out = out[: profile_filter.max_files]
    return out


def _license_state(spec: AcquisitionSpec, collection) -> str:
    """THE resolution (app/engines/licensing.py), for the spec this pass fetches by.
    This was a private copy of the check — CLAUDE.md invariant 9: "never
    re-implement the check" — that agreed with licensing only as long as
    nobody changed one of them (audit, 2026-09-13)."""
    from ..engines import licensing
    return licensing.state_for(collection, spec)


def _require_license_ack(spec: AcquisitionSpec, collection) -> None:
    """Raised before any listing or transport call — CLAUDE.md invariant 9:
    "before the first byte moves"."""
    from ..engines import licensing
    licensing.require_ack(collection, spec=spec, use="any byte moves from the origin")


def make_ack(terms_text_path: Path) -> str:
    """timestamp + sha256 of the terms text — CLAUDE.md invariant 9."""
    digest = hashlib.sha256(terms_text_path.read_bytes()).hexdigest()
    return f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}/{digest}"


def _select_extras(all_files: list[RemoteFile], spec: AcquisitionSpec,
                    extras_selected: tuple[str, ...],
                    louise: list[RemoteFile]) -> list[RemoteFile]:
    """The opted-in EXTRA files (spec.extras policy: local-only, never p2p).
    A file the base filters already claim is Louise data, never an extra —
    classification is exclusive so the counters never double-count."""
    import dataclasses
    if not extras_selected:
        return []
    louise_paths = {f.rel_path for f in louise}
    chosen: dict[str, RemoteFile] = {}
    for name in extras_selected:
        flt = spec.extras.get(name)
        if flt is None:
            continue
        includes, excludes = any_match(flt.include), any_match(flt.exclude)
        for f in all_files:
            if f.rel_path in louise_paths or f.rel_path in chosen:
                continue
            if includes(f.rel_path) and not excludes(f.rel_path):
                chosen[f.rel_path] = dataclasses.replace(f, extra=True)
    return sorted(chosen.values(), key=lambda f: f.rel_path)


def _listing_bound(stop, priority: Priority):
    """The pass's stop, bound around a listing so the transport can read it
    (`_current_stop()`). A bind is only the handle — no bucket draw, no
    lease (transfer/manager.py) — so listing traffic stays unmetered as it
    was (STATUS.md). Without a stop nothing is bound: a dry-run plan lists
    exactly as before."""
    if stop is None:
        from contextlib import nullcontext
        return nullcontext()
    return get_manager().bind(priority, Direction.DOWN, stop=stop)


def _stop_check(stop, what: str) -> None:
    if stop is not None and stop.is_set():
        raise TransferAborted(f"stopped {what}")


class ListingDeferred(TransportError):
    """A PASS'S LISTING THE ORIGIN REFUSED, or one asked while the endpoint
    cools down after refusing us: the pass is DEFERRED (deferral is not
    failure), asked again in `retry_in` seconds (app/node/worker.py arms it).
    München, 2026-12-04 22:00Z: the Met's trial ended on a 403, the restarted
    pass asked the listing five seconds later inside the endpoint's cool-down,
    met Imperva's block page, and was logged "failed" with nothing to ask it
    again before the discovery six hours away."""

    def __init__(self, message: str, retry_in: float, status: int | None = None) -> None:
        super().__init__(message)
        self.retry_in = retry_in
        self.status = status


def _list_once(transport, endpoint, spec: AcquisitionSpec, profile_filter, stop,
               priority: Priority, collection=None) -> list[RemoteFile]:
    """One endpoint's listing, for a pass (`stop` bound). THE LISTING IS A
    REQUEST LIKE A UNIT'S: an endpoint cooling down after refusing us is not
    asked, and a refusal of the listing (a status the spec declares in
    `refusal_statuses`) is handled as a unit's is (`_refused`: the operator's
    retry rule, AIMD's one decrease per episode, a trial's end) — then the
    pass is deferred (`ListingDeferred`) to when the endpoint may be asked
    again. A plan (no stop) lists as before."""
    if stop is None:
        with _listing_bound(stop, priority):
            return list(_list_endpoint(transport, endpoint, spec, profile_filter))
    manager = get_manager()
    key = endpoint.url                          # the pass's endpoint key (`rank_endpoints`)
    left = manager.cooled_for(key)
    if left > 0:
        raise ListingDeferred(f"{key}: the endpoint cools down after the origin refused us; "
                              f"not asked for {left:.0f} s", retry_in=left)
    try:
        with _listing_bound(stop, priority):
            return list(_list_endpoint(transport, endpoint, spec, profile_filter))
    except TransferAborted:
        raise
    except TransportError as e:
        status = refusal_status(spec, e)
        if status is None:
            raise
        _refused(endpoint, RemoteFile(rel_path="(the listing)"), spec, manager, key, status, e, collection)
        raise ListingDeferred(f"the origin refused the listing ({status}): {e}"[:600],
                              retry_in=manager.cooled_for(key), status=status) from e


def _list_and_filter(spec: AcquisitionSpec, profile: str,
                      snapshot: str | None = None,
                      endpoints: list | None = None,
                      extras_selected: tuple[str, ...] = (),
                      stop=None,
                      priority: Priority = Priority.BACKFILL,
                      until: float | None = None,
                      collection=None) -> list[RemoteFile]:
    # A STOP ENDS THE LISTING, not only the transfer after it. The listing
    # used to run with no stop at all — gutenberg's rsync listing is ~12
    # minutes — so a pause or SIGTERM arriving during it was seen only when
    # the pool started. Every listing now runs under `_listing_bound`, and
    # an abort RAISES TransferAborted; run_acquisition turns that into a
    # "stopped" result, never an error.
    # resolve_profile also understands a COMBINED profile ("tr,it") on an
    # additive source, where it is the union of those slices
    profile_filter = resolve_profile(spec, profile)
    transport = REGISTRY[spec.transport]
    all_files: list[RemoteFile] = []
    seen: set[str] = set()
    if snapshot and spec.snapshot_files is not None:
        # A pinned collection asks the origin for THAT dated snapshot, not
        # for whatever it currently calls latest. Those URLs are immutable,
        # which is what makes the corpus reproducible and shareable.
        candidates = list(spec.snapshot_files(snapshot))
    elif spec.probe_file and len(spec.endpoints) > 1:
        # MIRRORED source: the admission rule makes every listed mirror
        # structurally identical, so listing all of them is the same listing
        # N times — measured at 12 minutes EACH on gutenberg-epub (2.8M
        # entries). List from the best-ranked mirror only, falling to the
        # next on failure; the union semantic below stays for specs whose
        # endpoints genuinely carry different subsets.
        candidates = []
        last_error: Exception | None = None
        for endpoint in (endpoints if endpoints is not None else spec.endpoints):
            _stop_check(stop, f"before listing {endpoint.url}")
            try:
                # the base directory, then (09 §9.17 `updatefiles-dir`)
                # the update directory beside it
                candidates = _list_once(transport, endpoint, spec, profile_filter, stop, priority,
                                        collection)
                break
            except TransferAborted:
                # the STOP, not the mirror. TransferAborted IS a
                # TransportError: caught below, it marked this mirror down
                # for DOWN_S and listed the next one in full
                raise
            except TransportError as e:
                last_error = e
                mirrors.mark_down(endpoint.url)
        else:
            raise last_error or TransportError(f"{spec.source_id}: no endpoint could list")
    else:
        candidates = []
        for endpoint in spec.endpoints:
            _stop_check(stop, f"before listing {endpoint.url}")
            candidates.extend(_list_once(transport, endpoint, spec, profile_filter, stop, priority,
                                         collection))
    for f in candidates:
        if f.rel_path not in seen:
            seen.add(f.rel_path)
            all_files.append(f)
    if until is not None:
        # `records fetch --snapshot` on an origin of update files (06 §6.2's
        # cutoff_rule): the files published before the cutoff, by the
        # listing's own date. A file the listing gives no date cannot be
        # placed before it, and waits for a fetch without a cutoff
        all_files = [f for f in all_files if f.mtime is not None and f.mtime < until]
    louise = _apply_filters(all_files, spec.filters, profile_filter)
    return louise + _select_extras(all_files, spec, extras_selected, louise)


def _list_endpoint(transport, endpoint, spec: AcquisitionSpec, profile_filter):
    """One endpoint's listing: the spec's Inventory where it declares one (an
    origin that lists itself, asked for the profile's filter), else the
    transport's — the base directory, then (09 §9.17 `updatefiles-dir`) the
    update directory beside it."""
    if spec.inventory is not None:
        return spec.inventory.list(endpoint, spec, profile_filter)
    return updatefiles.listing(transport, endpoint, spec)


def is_adoptable(collection, f: RemoteFile) -> bool:
    """Is this file ALREADY on disk, complete, at the corpus path acquisition
    would fetch it to?

    Corpora arrive by routes other than this engine — a dataset copied from
    another machine, a `zfs send` of someone else's mirror, files staged by
    hand before the collection existed. Re-downloading bytes that are
    already sitting there is pure waste, and on a 238 GB corpus it is a
    week of someone's uplink.

    The test is size equality against the origin's declared size, which is
    the same freshness test `_is_pending` applies to a file this engine did
    fetch — so adoption grants no weaker a guarantee than a re-fetch would.
    An unknown remote size means we cannot tell complete from truncated, and
    then the honest answer is no.

    Content is still verified before the file is recorded (see
    `_adopt_one_file`): this predicate only decides whether it is worth
    looking."""
    if not f.size:
        return False
    dest = collection.corpus_dir / f.rel_path
    try:
        return dest.is_file() and dest.stat().st_size == f.size
    except OSError:
        return False


def _origin_says_complete(transport, endpoint, f: RemoteFile, dest: Path,
                          spec: AcquisitionSpec | None = None) -> bool:
    """For a file its spec lists WITHOUT a size: is the copy at `dest` as
    long as the origin says the file is?

    `is_adoptable` answers no to an unknown size, and for a listing that is
    the honest answer. But a dated dump's URL is immutable and its spec
    still carries no length — 09 §9.17 allows `size: null`, and once a Codex
    pins the file the size is inside `collection_id`, so it cannot be added
    later. Observed live 2026-09-14: the 27 GB enwiki dump, hard-linked into
    the pinned path, was fetched again because nothing could say it was
    complete. The origin can: the transport's `size_of` (a HEAD over HTTPS).
    Same test as `is_adoptable` once the size is known, and the same
    verification after it (`_adopt_one_file`). A transport that cannot say,
    or an origin that will not, leaves the file to the normal download."""
    if f.size:
        return False
    if getattr(getattr(spec, "inventory", None), "built_on_request", False):
        # the origin builds the file when asked (spec.Inventory): a HEAD
        # would cost it the build, and an equal length says nothing of
        # content; the listing and the path say whether a copy is current
        return False
    size_of = getattr(transport, "size_of", None)
    if size_of is None:
        return False
    try:
        if not dest.is_file():
            return False
        size = size_of(endpoint, f)
        return bool(size) and dest.stat().st_size == size
    except (OSError, TransportError):
        return False


def _plan_from_files(con, collection, spec: AcquisitionSpec, files: list[RemoteFile]) -> AcquisitionPlan:
    pending: list[RemoteFile] = []
    bytes_total = bytes_pending = 0
    files_adoptable = bytes_adoptable = 0
    for f in files:
        row = con.execute(
            "SELECT remote_size,remote_mtime,fetch_done FROM fetch_files "
            "WHERE source_id=? AND rel_path=?", (spec.source_id, f.rel_path)).fetchone()
        size = f.size or 0
        bytes_total += size
        is_pending = (spec.delta.mode == "zip-directory" or row is None or not row["fetch_done"]
                      or row["remote_size"] != f.size or row["remote_mtime"] != f.mtime)
        if is_pending:
            pending.append(f)
            if is_adoptable(collection, f):
                # counted as pending work (it still needs verifying and
                # recording) but NOT as bytes to move — the ETA and the disk
                # preflight below both read bytes_pending, and neither should
                # plan for a download that will not happen
                files_adoptable += 1
                bytes_adoptable += size
            else:
                bytes_pending += size
    return AcquisitionPlan(
        files_total=len(files), files_pending=len(pending),
        bytes_total=bytes_total, bytes_pending=bytes_pending,
        eta_seconds=round(bytes_pending / _DRY_RUN_ASSUMED_RATE_BPS, 1),
        license_state=_license_state(spec, collection),
        files_adoptable=files_adoptable, bytes_adoptable=bytes_adoptable,
    )


def effective_spec(collection, spec: AcquisitionSpec,
                   profile: str | None = None, stop=None) -> AcquisitionSpec:
    """The spec a collection ACTUALLY fetches by.

    `peer_source` (TOML; a magnet or .torrent path) redirects the whole
    acquisition to the PEER PLANE: same plugin, same profiles and filters,
    same license gate and disk preflight — but the bytes come from a peer's
    torrent instead of the origin. The torrent's own piece hashes replace
    origin checksum sidecars; dated snapshots do not apply (a torrent IS a
    frozen snapshot). Mirrors/probing are origin concepts and are dropped.

    A source that is a TORRENT COLLECTION (STATUS 5l: an index torrent
    listing per-slice members) expands to the members the PROFILE selects,
    in fetch order — one magnet on the peer, its profile choosing the
    languages; growing the profile adds members without a TOML edit.
    """
    from dataclasses import replace
    # THE INVENTORY'S OWN SPEC FOR THE COLLECTION, where it has one (eurlex on
    # parser 4: the listing that places each unit and the tree-first fetch)
    adapt = getattr(spec.inventory, "for_collection", None)
    if callable(adapt):
        spec = adapt(spec, collection)
    # A CODEX COLLECTION FETCHES BY ITS CODEX'S FILTERS — the identifying half
    # of the spec it was made from (09 §9.17) — never by a plugin's that has
    # moved since: wikipedia's parser 5 lists each run's page_props, and the
    # parser-4 collection must not fetch them, or its next scan would read
    # every document as changed (docs/notes/wikipedia-qids.md §3)
    codex = getattr(collection, "codex", None)
    pinned_filters = ((getattr(codex, "origin", None) and codex.origin.spec) or {}).get("filters")
    if pinned_filters:
        spec = replace(spec, filters=tuple(pinned_filters))
    # and BY ITS CODEX'S UPDATE DIRECTORY: `delta` is in the identifying half
    # too (09 §9.17), so the update files a collection takes are in the
    # directory its Codex names, never one a plugin's spec has moved to since.
    # Only for `updatefiles-dir`, where the Codex's subdir is what is fetched:
    # every other mode stays the plugin's, as it was (a Codex older than a
    # mode — normattiva's before `zip-directory` — must not lose it)
    pinned_delta = ((getattr(codex, "origin", None) and codex.origin.spec) or {}).get("delta")
    if isinstance(pinned_delta, dict) and pinned_delta.get("mode") == updatefiles.MODE \
            and spec.delta.mode == updatefiles.MODE and pinned_delta.get("subdir"):
        spec = replace(spec, delta=replace(spec.delta, updatefiles_subdir=pinned_delta["subdir"]))
    peers = peer_sources(collection)
    if not peers:
        return spec
    profile = profile or collection.profile or ""
    urls: list[str] = []
    for source in peers:
        index = _index_for(collection, source, stop)
        if index is None:
            urls.append(source)
            continue
        from . import torrent_collection
        hint = index.get("peer_hint") or ""
        for member in torrent_collection.members_for_profile(index, spec, profile):
            urls.append(torrent_collection.with_hint(member["magnet"], hint))
    # SEVERAL torrents (STATUS 5h: one per language of a pre-embedded
    # corpus) are several endpoints that each carry a DIFFERENT subset of
    # the tree: the listing is their union, and run_acquisition fetches
    # them one after the other in the order the TOML lists them — the
    # first language is complete, and the pipeline busy on it, while the
    # rest still arrives.
    return replace(spec,
                   transport=Transport.TORRENT,
                   endpoints=tuple(Endpoint(transport=Transport.TORRENT, url=u) for u in urls),
                   checksums=ChecksumSource(kind="none"),
                   probe_file=None, snapshot_files=None, snapshot_index=None)


def _index_for(collection, source: str, stop=None) -> dict | None:
    """The torrent-collection index behind `source`, resolving it on first
    sight (a few hundred KB from the swarm); None for a plain torrent or
    when it cannot be reached yet (the source then stands as itself and
    the transport reports the outage per file, never a crash here).

    A STOP is not "unreachable": it propagates. Swallowed, a pause during
    the resolve would read as "plain torrent for now" and the pass would
    carry on listing the index torrent itself as the corpus."""
    from . import torrent_collection
    cached = torrent_collection.cached_index(collection, source)
    if cached is not None:
        return cached
    try:
        return torrent_collection.resolve(collection, source, stop=stop)
    except TransferAborted:
        raise
    except Exception:   # noqa: BLE001 — unresolved is "plain torrent for now"
        return None


def peer_sources(collection) -> tuple[str, ...]:
    """The collection's peer-plane sources: `peer_source` in the TOML is
    one magnet/.torrent or several, one per line (or comma-separated)."""
    raw = getattr(collection, "peer_source", None)
    if not raw:
        return ()
    if isinstance(raw, (list, tuple)):
        items = [str(x) for x in raw]
    else:
        items = str(raw).replace(",", "\n").split("\n")
    return tuple(s.strip() for s in items if s.strip())


def plan_acquisition(con, collection, spec: AcquisitionSpec, profile: str,
                     until: float | None = None) -> AcquisitionPlan:
    """Read-only: list, filter, gate-check (but never refuse) — the
    --dry-run / status half. Never raises on a missing license ack; reports
    license_state instead so an operator can see what's blocking them."""
    spec = fetch_settings.effective_spec(spec, fetch_settings.applied(collection))
    if _license_state(spec, collection) == "missing":
        # invariant 9, "before the first byte moves": a dry run LISTS the
        # origin, and for a peer source resolves an index torrent from the
        # swarm — it did both for a collection whose terms were never
        # acknowledged (audit, 2026-09-13). The plan names what blocks it
        # and lists nothing.
        return _plan_from_files(con, collection, spec, [])
    spec = effective_spec(collection, spec, profile)
    files = _list_and_filter(spec, profile, getattr(collection, "snapshot", None), until=until)
    return _plan_from_files(con, collection, spec, files)


def _upsert_fetched(con, source_id: str, f: RemoteFile, endpoint_url: str, local_path: str,
                     bytes_fetched: int, blake2: str, profile: str) -> None:
    con.execute(
        "INSERT INTO fetch_files(source_id,rel_path,endpoint_url,remote_size,remote_mtime,"
        "local_path,bytes_fetched,blake2,fetch_done,fetch_version,profile,error,retries,"
        "extra,updated_at) VALUES(?,?,?,?,?,?,?,?,1,?,?,NULL,0,?,?) "
        "ON CONFLICT(source_id,rel_path) DO UPDATE SET "
        "endpoint_url=excluded.endpoint_url,remote_size=excluded.remote_size,"
        "remote_mtime=excluded.remote_mtime,local_path=excluded.local_path,"
        "bytes_fetched=excluded.bytes_fetched,blake2=COALESCE(excluded.blake2,fetch_files.blake2),fetch_done=1,"
        "fetch_version=excluded.fetch_version,profile=excluded.profile,error=NULL,"
        "extra=excluded.extra,updated_at=excluded.updated_at",
        (source_id, f.rel_path, endpoint_url, f.size, f.mtime, local_path, bytes_fetched,
         blake2, config.FETCH_VERSION, profile, int(f.extra), int(time.time())))


#: A transport that dropped mid-stream said nothing about the FILE. Both
#: of these are the mirror going away, verbatim from rsync.
_TRANSIENT = ("connection reset by peer", "connection unexpectedly closed",
              # an FTP stream of another size than the listing's exact one
              # (transport_ftp: NCBI's front restarting its read inside one
              # RETR, 2026-12-23) — the origin's episode, not the file
              "the stream is not the listed file",
              "error in socket io", "error in rsync protocol data stream",
              "connection timed out", "connection refused",
              "temporary failure in name resolution", "broken pipe",
              # measured on gutenberg 2026-09-14, all written as FILE errors
              # on the first attempt while the mirror was the one failing:
              # ibiblio refusing new connections for minutes at a time
              # (rsync exit 10, "No route to host"), accepting and never
              # greeting (exit 35), going silent mid-file (exit 30), and
              # the transport's own wall-clock deadline on files that take
              # 3 s on the other mirror. A daemon at its connection cap
              # says "max connections".
              "no route to host", "timeout waiting for daemon connection",
              "timeout in data send/receive", "timed out after",
              "max connections",
              # HTTPS: a read that timed out, a dropped connection, the
              # origin's own 5xx — an episode of the origin, never the file
              # (Normattiva 2026-10-13: eight seconds of 500s to Range
              # requests, three files)
              "read operation timed out", "readtimeout", "connecttimeout",
              "server disconnected", "remoteprotocolerror", "readerror",
              " 500 to ", " 502 to ", " 503 to ", " 504 to ",
              # a whole-file GET the origin answered 5xx (httpx's own
              # wording, transport_https.fetch_one): NeuRIS answers 503 past
              # its 600 requests a minute (its rate-limiting guide)
              "server error '5",
              # A CELLAR WINDOW ASKED AGAIN (cellar._window_files, backoff.Deferred,
              # "worded so engine.transient reads it"): rows moved between its
              # pages, fewer or more rows than its count — Cellar changing under
              # the listing, never the unit (architecture, 2026-12-17: the short
              # window's "connection timed out" was not true when Cellar moved)
              "; listed again",
              # the rsync transport's own verdict on an exit 0 whose fork
              # kept the pipes and had to be killed (_raise_unless_clean):
              # not the file, and not known to be the mirror — a retry,
              # reported only once it repeats past DEFER_ATTEMPTS
              "still held its output")

#: How many times one file may be dropped on the floor before the
#: deferral is reported as an error. Low, because a file that cannot
#: cross after this many mirror attempts is no longer "the mirror is
#: flaky", it is something an operator should see.
DEFER_ATTEMPTS = 4


def transient(error: str) -> bool:
    """Is this the endpoint going away, rather than the file being bad?"""
    low = (error or "").lower()
    return any(marker in low for marker in _TRANSIENT)


def _upsert_failed(con, source_id: str, f: RemoteFile, endpoint_url: str, bytes_fetched: int,
                    profile: str, error: str) -> None:
    """Record a failed fetch — as a DEFERRAL while it is only the mirror.

    CLAUDE.md: "Deferral is not failure: an unreachable endpoint ... never
    writes an error to a document." A dropped rsync connection is the
    definition of an unreachable endpoint, and every one of them was
    being written to `error`.

    Measured on gutenberg 2026-09-13, mid-fetch: 9,480 of 91,863 rows
    errored, and every single one was

        rsync ... exit 12: read error: Connection reset by peer (104)

    from a mirror that rotates under us (`ftp.ibiblio.org` recorded,
    `aleph.gutenberg.org` in the message). Nothing was lost — `_is_pending`
    gates on `fetch_done`/size/mtime and has never looked at `error` or
    `retries`, so each one is picked up again on the next pass — but the
    operator's only summary of fetch health counted mirror flakiness as
    failure. It read as "errors=9,469 and climbing", and it cost an
    investigation to find out that it meant nothing.

    So this is a REPORTING change and deliberately nothing more: retry
    behaviour is identical either way, because no selection has ever
    consulted either column. `retries` still counts every attempt, which
    is what bounds the quiet: after DEFER_ATTEMPTS the deferral is
    reported as an error, so a file that genuinely cannot cross still
    reaches a human instead of retrying in silence forever.

    THE VERSION THAT FAILED is recorded (review 2026-11-21, Q3): the
    listing's size and date, where it states them, so `_backing_off` holds
    the wait to the file that failed. Until then a conflict kept the FIRST
    failure's size and date, and every later listing that dated the file
    otherwise read as "the origin published another file", tried at once,
    every pass — a retry storm on every collection whose file moved once
    (and on a held file whose newer version fails, whose row stayed done).
    A row whose held version is older than the one that failed is not done:
    its version is not held (`_is_pending` would otherwise read the failed
    version as current). A size or date the listing does not state keeps
    the one recorded.
    """
    previous = con.execute(
        "SELECT retries FROM fetch_files WHERE source_id=? AND rel_path=?",
        (source_id, f.rel_path)).fetchone()
    attempts = int(previous["retries"] if previous else 0) + 1
    quiet = transient(error) and attempts < DEFER_ATTEMPTS
    stored = None if quiet else error[:500]
    con.execute(
        "INSERT INTO fetch_files(source_id,rel_path,endpoint_url,remote_size,remote_mtime,"
        "bytes_fetched,fetch_done,profile,error,retries,extra,updated_at) "
        "VALUES(?,?,?,?,?,?,0,?,?,1,?,?) "
        "ON CONFLICT(source_id,rel_path) DO UPDATE SET "
        "bytes_fetched=excluded.bytes_fetched,error=excluded.error,retries=retries+1,"
        # every SET reads the row as it was: the done flag judged on the old version
        "fetch_done=CASE WHEN (excluded.remote_size IS NOT NULL "
        "AND excluded.remote_size IS NOT fetch_files.remote_size) OR (excluded.remote_mtime IS NOT NULL "
        "AND excluded.remote_mtime IS NOT fetch_files.remote_mtime) THEN 0 ELSE fetch_files.fetch_done END,"
        "remote_size=COALESCE(excluded.remote_size,fetch_files.remote_size),"
        "remote_mtime=COALESCE(excluded.remote_mtime,fetch_files.remote_mtime),"
        "extra=excluded.extra,updated_at=excluded.updated_at",
        (source_id, f.rel_path, endpoint_url, f.size, f.mtime, bytes_fetched, profile,
         stored, int(f.extra), int(time.time())))


def _upsert_aborted(con, source_id: str, f: RemoteFile, endpoint_url: str, bytes_fetched: int,
                     profile: str) -> None:
    """A clean SIGTERM is NOT a failure and must not go through
    _upsert_failed: incrementing `retries` would permanently blacklist a
    healthy file after MAX_RETRIES restarts, and writing an `error` would fill
    the operator's log with fake errors. Records truthful partial progress and
    clears any stale error, leaving `retries` alone (CLAUDE.md invariant 2:
    "SIGTERM = ... exit 0")."""
    con.execute(
        "INSERT INTO fetch_files(source_id,rel_path,endpoint_url,remote_size,remote_mtime,"
        "bytes_fetched,fetch_done,profile,error,retries,extra,updated_at) "
        "VALUES(?,?,?,?,?,?,0,?,NULL,0,?,?) "
        "ON CONFLICT(source_id,rel_path) DO UPDATE SET "
        "bytes_fetched=excluded.bytes_fetched,error=NULL,extra=excluded.extra,"
        "updated_at=excluded.updated_at",
        (source_id, f.rel_path, endpoint_url, f.size, f.mtime, bytes_fetched, profile,
         int(f.extra), int(time.time())))


@dataclass
class _FileResult:
    """One file's outcome, produced by a worker thread and applied to the
    manifest by the caller's thread — workers never touch `con` (SQLite
    connections are thread-affine) and never touch db.log_event either."""
    remote: RemoteFile
    endpoint_url: str
    status: str                    # "fetched" | "failed" | "aborted"
    size: int = 0
    digest: str | None = None
    bytes_now: int = 0
    error: str | None = None
    adopted: bool = False          # already on disk: verified, recorded, not downloaded
    # What this file actually COST: bytes that crossed the network (a resumed
    # file moves less than its size) and the seconds they took. Fed to
    # app/store/stats.py so the Stats page reports a measured rate instead of the
    # planner's assumed constant.
    moved: int = 0
    seconds: float = 0.0


@dataclass
class _WorkItem:
    """A data file plus, when the origin publishes one and it isn't already on
    disk, its checksum sidecar. Pairing them in ONE work item replaces the old
    global "all sidecars first" barrier: it keeps P0.4's ordering guarantee
    (the sidecar lands before its data file is verified), it parallelises
    fully instead of stalling on a 1,200-file prologue, and it makes
    structurally impossible the hole where a FAILED sidecar left
    verify_sidecar silently no-opping and the data file marked fetch_done=1
    unverified."""
    data: RemoteFile | None
    sidecar: RemoteFile | None = None


#: THE WAIT AFTER A FAILED ATTEMPT (operator, 2026-11-07: "Be gentle, if it fails and there is no wait and
#: retry logic, retry every 1, 5, 10, 30, 60, 120 minutes, then every 120 minutes only. This for all the
#: collections, since fetching must be a common engine"). A file whose last attempt failed (its `retries`
#: count, kept by _upsert_failed) is not pending again until this long after that attempt (`updated_at`):
#: the n-th failure waits RETRY_BACKOFF_S[n-1], and every later one the last entry. Until 2026-11-07 nothing
#: waited: `_is_pending` never read `retries`, so each pass retried a failing file at once, and an agent that
#: re-ran a failing fetch hammered the origin (a block, earlier). One rule for every collection, here, where
#: every pass selects its files. A clean stop (_upsert_aborted) does not add an attempt, so a file stopped
#: mid-transfer with no failure behind it resumes at once.
RETRY_BACKOFF_S = (60, 300, 600, 1800, 3600, 7200)


def retry_wait_s(failures: int) -> int:
    """Seconds to wait after the `failures`-th failed attempt (0: none failed, no wait)."""
    if failures <= 0:
        return 0
    return RETRY_BACKOFF_S[min(failures, len(RETRY_BACKOFF_S)) - 1]


def _backing_off(con, spec: AcquisitionSpec, f: RemoteFile, *, now: float | None = None) -> bool:
    """Is this file, pending by its listing, still waiting out the backoff of its last failure?"""
    row = con.execute(
        "SELECT fetch_done,retries,updated_at,remote_size,remote_mtime FROM fetch_files "
        "WHERE source_id=? AND rel_path=?", (spec.source_id, f.rel_path)).fetchone()
    if row is None or row["fetch_done"] or not row["retries"]:
        return False
    # the row holds the version that last failed (_upsert_failed); a size or
    # date the listing does not state is no evidence of another file
    if (f.size is not None and row["remote_size"] != f.size) or \
            (f.mtime is not None and row["remote_mtime"] != f.mtime):
        return False            # the origin published another file: a new file, tried at once
    now = time.time() if now is None else now
    return now < int(row["updated_at"] or 0) + retry_wait_s(int(row["retries"]))


def _is_pending(con, spec: AcquisitionSpec, f: RemoteFile) -> bool:
    if export_job.is_export(f):
        # a file the origin builds on request names no size or date either:
        # every pass asks the origin's update feed whether its partition
        # moved, and adopts the copy when it did not (_export_fetch)
        return True
    if spec.delta.mode == "zip-directory":
        # the origin rebuilds the file in place and its listing names no size
        # or date to compare: every pass asks the file's own directory
        # (app/acquire/zipdelta.py) — a few MB — what changed
        return True
    row = con.execute(
        "SELECT remote_size,remote_mtime,fetch_done FROM fetch_files "
        "WHERE source_id=? AND rel_path=?", (spec.source_id, f.rel_path)).fetchone()
    return (row is None or not row["fetch_done"]
            or row["remote_size"] != f.size or row["remote_mtime"] != f.mtime)


def _pending_and_waiting(con, spec: AcquisitionSpec, files: list[RemoteFile], *,
                         now: float | None = None) -> tuple[set[str], set[str]]:
    """`_is_pending` and `_backing_off` for a whole listing, in ONE ordered
    walk of the source's rows (the operator, 2026-12-17: "Stop the restarts
    from slowing the Met fetch"; every restart re-planned the Met's 503,975
    units with one point query each, and the backoff a second for each
    pending one — "the per-file checks 54.2 s" at each of ten restarts a
    day). A MERGE JOIN, the textbook one: the listing sorted by `rel_path`,
    the rows read in the primary key's order (`ORDER BY rel_path` under
    `source_id = ?`, the index itself, sequential pages, no TEMP B-TREE), the
    two walked side by side, nothing held but the two cursors. SQLite's
    BINARY collation compares UTF-8 bytes, which order as Python compares
    code points. Same answers as the per-file functions, which stay for
    their other callers (tests/acquire/test_pending_walk.py)."""
    now = time.time() if now is None else now
    pending: set[str] = set()
    waiting: set[str] = set()
    always = spec.delta.mode == "zip-directory"
    ordered = sorted(files, key=lambda f: f.rel_path)
    rows = con.execute(
        "SELECT rel_path,remote_size,remote_mtime,fetch_done,retries,updated_at FROM fetch_files "
        "WHERE source_id=? ORDER BY rel_path", (spec.source_id,))
    row = next(rows, None)
    for f in ordered:
        while row is not None and row[0] < f.rel_path:
            row = next(rows, None)
        here = row if row is not None and row[0] == f.rel_path else None
        if not (always or export_job.is_export(f)) and here is not None \
                and here[3] and here[1] == f.size and here[2] == f.mtime:
            continue                                     # current
        pending.add(f.rel_path)
        if here is None:
            continue
        _, size, mtime, done, retries, updated_at = here
        if done or not retries:
            continue
        if (f.size is not None and size != f.size) or (f.mtime is not None and mtime != f.mtime):
            continue                                     # another file: tried at once
        if now < int(updated_at or 0) + retry_wait_s(int(retries)):
            waiting.add(f.rel_path)
    return pending, waiting


def _build_work_items(files: list[RemoteFile], pending: set[str],
                       spec: AcquisitionSpec) -> list[_WorkItem]:
    suffix = spec.checksums.sidecar_suffix if spec.checksums.kind == "sidecar" else None
    sidecars: dict[str, RemoteFile] = {}
    data_files: list[RemoteFile] = []
    for f in files:
        if suffix and f.rel_path.endswith(suffix):
            sidecars[f.rel_path[: -len(suffix)]] = f
        else:
            data_files.append(f)

    items: list[_WorkItem] = []
    paired: set[str] = set()
    for f in data_files:
        sidecar = sidecars.get(f.rel_path)
        sidecar_pending = sidecar is not None and sidecar.rel_path in pending
        if sidecar_pending:
            paired.add(sidecar.rel_path)
        if f.rel_path in pending or sidecar_pending:
            items.append(_WorkItem(data=f if f.rel_path in pending else None,
                                    sidecar=sidecar if sidecar_pending else None))
    # sidecars whose data file was filtered out of this profile entirely
    for rel_path, sidecar in sidecars.items():
        if sidecar.rel_path in pending and sidecar.rel_path not in paired:
            items.append(_WorkItem(data=None, sidecar=sidecar))
    return items


_SEGMENT_MIN_BYTES = 32 << 20    # below this, splitting costs more than it saves


def _segments_for(manager, endpoint, spec, f: RemoteFile) -> int:
    """How many connections to open for ONE file.

    Three ceilings, all of them etiquette rather than performance:
      - the operator's opt-in (platform.toml transfer.segments_per_file,
        default 1 — §5.2 keeps this default-off against origins)
      - the endpoint's own connection allowance, so splitting a file can
        never smuggle in more sockets than `per_endpoint`, Endpoint.max_conns
        and the spec's RateLimit.max_conns already permit
      - a size floor: three extra round trips to parallelise a 2 MB file is
        cost with no benefit
    """
    configured = manager.platform.transfer.segments_per_file
    if configured <= 1 or not f.size or f.size < _SEGMENT_MIN_BYTES:
        return 1
    return max(1, min(configured, manager.endpoint_slots(endpoint, spec)))


def _adopt_one_file(f: RemoteFile, collection, spec: AcquisitionSpec) -> _FileResult | None:
    """Record an already-present file as fetched, moving zero bytes.

    Verification is the SAME call a real fetch makes, on the same path, so
    an adopted row carries exactly the evidence a fetched row does — a
    sidecar mismatch or an unreadable file returns None and the caller
    downloads it properly. Adoption is a shortcut past the transfer, never
    past the checking.

    Throughput is deliberately NOT recorded: no bytes crossed the network,
    and feeding "size bytes in ~0 seconds" to the endpoint's rate estimate
    would tell the scheduler this origin is infinitely fast."""
    dest = collection.corpus_dir / f.rel_path
    try:
        digest = checksum.digest_and_verify(dest, spec.checksums)
    except Exception:   # noqa: BLE001 — same breadth as the fetch path
        # The bytes on disk are not the bytes the origin is serving. Say
        # nothing here; returning None puts the file back on the normal
        # download path, which overwrites it.
        return None
    part = dest.with_name(dest.name + ".part")
    if part.is_file():
        # Stale by construction: the destination is complete and verified,
        # so a leftover .part is a dead partial. Left in place it would be
        # read as a resume offset by a future re-fetch (FETCH_VERSION bump)
        # and a Range request would append to an already-complete file.
        try:
            part.unlink()
        except OSError:
            pass
    return _FileResult(remote=f, endpoint_url="(adopted from disk)",
                        status="fetched", size=f.size or dest.stat().st_size,
                        digest=digest, adopted=True)


def _writes_under(collection) -> "tuple[Path, ...] | None":
    """Where a pass of `collection` writes its files: its corpus, and its
    part of the staging area (`_staging_target`) where one is set — the claim's
    lock is handed to the writers there (`claim.passing_locks`; the delta read:
    with staging live on the node, a staged `.part` was handed no lock)."""
    corpus = getattr(collection, "corpus_dir", None)
    if corpus is None:
        return None
    out = [Path(corpus)]
    if config.ACQUIRE_STAGING_DIR is not None:
        out.append(config.ACQUIRE_STAGING_DIR / collection.name)
    return tuple(out)


def _part_origin(part: Path) -> Path:
    """The listed identity of the remote file a `.part` was begun from
    (`_resume_offset`): beside it, hidden, ending in `.part` as a partial
    does, so whatever passes over partials passes over it too."""
    return part.with_name("." + part.name.removesuffix(".part") + ".origin.part")


def _resume_offset(part: Path, f: RemoteFile) -> int:
    """WHERE A FILE'S STREAM RESUMES: the `.part`'s size — but only while the
    origin still lists the file the `.part` was begun from. A Range (or FTP
    REST) appended to the bytes of an earlier version gives a file that is
    neither (2026-12-23, pubmed26n1775.xml.gz landed from staging with md5
    fe10999e… against its sidecar's 8ee27493…, while the origin served
    8ee27493…; the sidecar caught it, an origin without one would not). So the
    listing's size, mtime and checksum are written beside a `.part` when it is
    begun, and a `.part` whose note differs, or that is longer than the size
    listed, is begun again. Listed identity only decides to START OVER, never
    that two versions are the same: the verification of the landed file
    (`_verified`) still judges its content. A `.part` with no note (begun
    before this rule) resumes as before, unless longer than the size listed.

    THE STANDARD, NOT ADOPTED: HTTP's If-Range with the origin's validator
    (RFC 9110 §13.1.5) makes the server answer the whole file when it changed;
    it needs the validator kept per `.part` all the same, covers HTTPS alone
    (not FTP's REST, which pubmed uses) and depends on each origin sending a
    strong ETag. The note here is transport-neutral."""
    mark = _part_origin(part)
    stated = json.dumps({"checksum": f.checksum, "mtime": f.mtime, "size": f.size}, sort_keys=True)
    if part.is_file():
        have = part.stat().st_size
        try:
            held: str | None = mark.read_text()
        except FileNotFoundError:
            held = stated if have and not (f.size and have > f.size) else None   # begun before the note
        except OSError:
            held = None
        if held == stated and not (f.size and have > f.size):
            return have
        part.unlink(missing_ok=True)
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text(stated)
    except OSError:
        pass                    # without its note a `.part` resumes as one begun before it
    return 0


def _staged_path(collection, f: RemoteFile) -> Path | None:
    """Where `_staging_target` lands `f` when the staging area takes it."""
    base = config.ACQUIRE_STAGING_DIR
    return None if base is None else base / collection.name / f.rel_path


def _staging_target(collection, f: RemoteFile, dest: Path) -> Path:
    """Where the streaming transports WRITE (STATUS 5i): the staging area
    on fast storage when config.ACQUIRE_STAGING_DIR names one and it has
    room for this file, else the destination itself. A download arrives as
    a sequential stream either way; what staging buys is that the corpus
    volume (an HDD pool) sees one sequential copy per file instead of the
    transport's chunk-by-chunk writes, and the `.part` of an
    interrupted file resumes from the staging area."""
    base = config.ACQUIRE_STAGING_DIR
    if base is None:
        return dest
    try:
        base.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(base).free
    except OSError:
        return dest
    need = int((f.size or 0) * 1.2) + (64 << 20)
    if free < need:
        return dest                     # too big for the staging area: in place
    target = _staged_path(collection, f)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _verified(land: Path, dest: Path, spec: AcquisitionSpec) -> str:
    """The landed file's digest, its origin sidecar checked. A file landed
    in the STAGING area is checked against the sidecar at its corpus
    destination, where the sidecar's own fetch promoted it: looked up beside
    the staged copy it was never there, and a corrupt file passed."""
    if land == dest:
        return checksum.digest_and_verify(land, spec.checksums)
    return checksum.digest_and_verify(land, spec.checksums, sidecar_for=dest)


def _promote(land: Path, dest: Path) -> None:
    """Move a verified file from the staging area into the corpus — one
    sequential copy across volumes, then the staging copy is gone. The move
    keeps the origin's time the landing gave the staged copy
    (transport_https.land) — but where the held copy has its size and second
    and other bytes, the promoted file takes the write time, as `land` does in
    place: a stamp that did not move would hide the change from every reader
    that keys on it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    hides = transport_https.stamp_hides_a_change(land, dest)
    shutil.move(str(land), str(dest))
    if hides:
        transport_https.say_write_time_kept(dest)
        with contextlib.suppress(OSError):
            os.utime(dest)


def _zip_delta(endpoint, f: RemoteFile, dest: Path, spec: AcquisitionSpec, manager,
               endpoint_key: str) -> _FileResult | None:
    """09 §9.17 `delta.mode: "zip-directory"` (review §3.10): the file on disk
    brought up to the origin's by its central directory and one Range per
    changed member (app/acquire/zipdelta.py). None hands the file to the
    whole fetch: no copy on disk yet, an origin that will not serve ranges,
    a member that does not check out, or a delta that would move more than
    half the file. The budget is drawn per byte as it arrives, which is also
    where a stop is seen (invariant 5; app/acquire/budget.py)."""
    if spec.delta.mode != "zip-directory" or not dest.is_file():
        return None
    from . import zipdelta
    url = transport_https._url(endpoint, f)
    reader = zipdelta.HttpRangeReader(url, transport_https.headers_for(endpoint))
    out = dest.with_name(dest.name + ".delta")
    started = time.monotonic()
    try:
        got = zipdelta.update(reader, dest, out)
        if got.unchanged:
            # the directory says the copy IS the origin's file: adopted,
            # nothing written, nothing hashed (the directory's CRC-32 per
            # member is the verification); the row keeps the digest the
            # last fetch wrote (2026-10-13: 21 zips were rewritten and
            # re-hashed every pass before this)
            elapsed = time.monotonic() - started
            manager.record_throughput(endpoint_key, got.bytes_read, elapsed)
            return _FileResult(remote=f, endpoint_url=endpoint.url, status="fetched",
                                size=dest.stat().st_size, digest=None, adopted=True,
                                moved=got.bytes_read, seconds=elapsed)
        digest = checksum.digest_and_verify(out, spec.checksums)
        os.replace(out, dest)
    except TransferAborted:
        out.unlink(missing_ok=True)
        raise
    except (zipdelta.DeltaNotWorthIt, zipdelta.MemberMismatch, zipfile.BadZipFile,
            OSError, ValueError) as e:
        # the directory WAS read and says the copy differs too much, or a
        # member did not check out: the whole fetch follows, and the copy is
        # not adopted by its size (D4); the reason is the worker's to see
        out.unlink(missing_ok=True)
        _zip_delta_fallbacks.append(f"{f.rel_path}: {type(e).__name__}: {e}"[:300])
        del _zip_delta_fallbacks[:-50]
        return _DELTA_DECLINED
    except zipdelta.RangeUnsupported as e:
        # an origin that will not serve ranges cannot be checked by its
        # directory at all: the pre-delta rules apply (adoption by the size
        # the origin states, else the whole fetch)
        out.unlink(missing_ok=True)
        _zip_delta_fallbacks.append(f"{f.rel_path}: {type(e).__name__}: {e}"[:300])
        del _zip_delta_fallbacks[:-50]
        return None
    except TransportError as e:
        # the directory could not be read THIS pass (a 5xx episode, a timeout
        # past the reader's retries — 2026-10-13: three files failed in eight
        # seconds of 500s, one of them complete on disk): nothing is known
        # about the file, so the copy on disk stands and the row is left as
        # it was; the next pass asks again. Never a failure of the file.
        out.unlink(missing_ok=True)
        _zip_delta_fallbacks.append(f"{f.rel_path}: directory unread, the copy stands: "
                                    f"{type(e).__name__}: {e}"[:300])
        del _zip_delta_fallbacks[:-50]
        return _FileResult(remote=f, endpoint_url=endpoint.url, status="deferred",
                            size=dest.stat().st_size, error=f"{type(e).__name__}: {e}"[:300])
    elapsed = time.monotonic() - started
    manager.record_throughput(endpoint_key, got.bytes_read, elapsed)
    return _FileResult(remote=f, endpoint_url=endpoint.url, status="fetched",
                        size=dest.stat().st_size, digest=digest,
                        moved=got.bytes_read, seconds=elapsed)


#: how many times one file's stream is resumed within a round after the
#: origin's episode (a timeout, a drop, a 5xx, 408, 429) before it is
#: deferred to the next: backoff.py's default (2026-11-14; before it, a second
#: apart and doubling, which outlasted an eight-second episode of 5xx on
#: 2026-10-13 but honoured no Retry-After and cooled nothing down)
STREAM_ATTEMPTS = _backoff_defaults.DEFAULT_ATTEMPTS
#: why the last zip deltas fell back to the whole fetch, for the log line
_zip_delta_fallbacks: list[str] = []
#: a delta that was tried and declined: the origin's directory said the
#: file differs, so the copy on disk is NOT adopted by its size (D4) — the
#: whole fetch follows
_DELTA_DECLINED = object()


def _export_fetch(endpoint, f: RemoteFile, collection, spec: AcquisitionSpec,
                  manager, endpoint_key: str) -> _FileResult:
    """A file the origin BUILDS on request (app/acquire/export_job.py; 09
    §9.17 amended 2026-10-13): adopted when the origin's update feed, read
    since the copy's own mtime, names no act of its partition; re-exported
    when it does; left standing (deferred) when the feed cannot be read —
    never a failure of the file for the feed's fault. Raises as the normal
    path raises; `_fetch_one_file` turns that into the file's outcome."""
    dest = collection.corpus_dir / f.rel_path
    api = export_job.api_root(endpoint.url)
    headers = transport_https.headers_for(endpoint)
    partition = export_job.partition_of(f)
    if dest.is_file():
        try:
            updated = export_job.updated_since(api, dest.stat().st_mtime, headers=headers)
        except TransportError as e:
            _zip_delta_fallbacks.append(f"{f.rel_path}: update feed unread, the copy stands: "
                                        f"{type(e).__name__}: {e}"[:300])
            del _zip_delta_fallbacks[:-50]
            return _FileResult(remote=f, endpoint_url=endpoint.url, status="deferred",
                                size=dest.stat().st_size, error=f"{type(e).__name__}: {e}"[:300])
        if not export_job.partition_touched(partition, updated):
            adopted = _adopt_one_file(f, collection, spec)
            if adopted is not None:
                return adopted
    started = time.monotonic()
    body = export_job.body_for(partition, vigenza_day=time.strftime("%Y-%m-%d", time.gmtime()))
    size = export_job.run(api, body, dest, headers=headers)
    elapsed = time.monotonic() - started
    manager.record_throughput(endpoint_key, size, elapsed)
    digest = checksum.digest_and_verify(dest, spec.checksums)
    return _FileResult(remote=f, endpoint_url=endpoint.url, status="fetched",
                        size=size, digest=digest, moved=size, seconds=elapsed)


#: how often a unit fetcher's `reports` are said during a pass (and once at
#: its end): what it counted, as events, from the recording thread
UNIT_REPORT_S = 300.0


def _unit_reports(con, spec: AcquisitionSpec, last: list[float], *, final: bool = False) -> None:
    """The spec's unit fetcher's `reports()` as events, at most every
    UNIT_REPORT_S (spec.UnitFetcher; 2026-11-14: the Italian EUR-Lex pass
    computed where each unit's tree came from and dropped it)."""
    reports = getattr(spec.unit_fetcher, "reports", None) if spec.unit_fetcher is not None else None
    if reports is None or (not final and time.monotonic() - last[0] < UNIT_REPORT_S):
        return
    last[0] = time.monotonic()
    for note in reports():
        db.log_event(con, "info", "acquire", str(note)[:400])


#: how often a pass says how far it is (`_pass_progress`)
PASS_PROGRESS_S = UNIT_REPORT_S


def _pass_progress(con, counters: dict, total: int, last: list[float]) -> None:
    """THE PASS SAYS HOW FAR IT IS, at most every PASS_PROGRESS_S (München,
    2026-12-04: 36 minutes of the Met's pass said nothing after its listing,
    while it adopted a held unit every 2 s): its units done of those it
    planned, adopted from disk apart from fetched."""
    if time.monotonic() - last[0] < PASS_PROGRESS_S:
        return
    last[0] = time.monotonic()
    done = counters["fetched"] + counters["failed"] + counters["aborted"] + counters["deferred"]
    db.log_event(con, "info", "acquire",
                 f"pass: {done:,} of {total:,} planned — {counters['adopted']:,} adopted from disk "
                 f"(nothing asked), {counters['fetched'] - counters['adopted']:,} fetched, "
                 f"{counters['failed']:,} failed")


#: an HTTP status as httpx and our transports word it: "Client error '403
#: Forbidden'" (raise_for_status), "met: 403 to <url>" (our own)
_STATUS_IN = re.compile(r"'(\d{3}) [A-Za-z]|\b(\d{3}) to ")


def refusal_status(spec: AcquisitionSpec, error: BaseException | str) -> int | None:
    """The status with which the ORIGIN REFUSED US, when the spec declares it
    one of its `refusal_statuses` (a WAF's 403, a rate limit's 429); None for
    any other error, which stays the file's or the transport's."""
    statuses = tuple(getattr(getattr(spec, "etiquette", None), "refusal_statuses", ()) or ())
    if not statuses:
        return None
    if isinstance(error, Refused):
        return error.status if error.status in statuses else None
    for m in _STATUS_IN.finditer(str(error)):
        code = int(m.group(1) or m.group(2))
        if code in statuses:
            return code
    return None


def _refused(endpoint, f: RemoteFile, spec: AcquisitionSpec, manager, endpoint_key: str,
             status: int, error: BaseException, collection=None) -> _FileResult:
    """A unit the origin refused: DEFERRED (deferral is not failure), the
    endpoint cooled down for every worker sharing it — the spec's
    `refusal_cool_s`, or the Retry-After where the origin gave one — so no
    further unit starts on it this pass (`pool._acquire_slot` defers them,
    nothing written)."""
    asked = getattr(error, "retry_after_s", None)
    # ONE DECREASE PER EPISODE (NewReno, RFC 6582; Architecture, #1086): the
    # refusals of the requests already in flight when the first came are the
    # same episode — only a refusal on an endpoint NOT already cooling halves
    episode_new = manager.cooled_for(endpoint_key) <= 0
    base = getattr(spec.etiquette, "refusal_backoff_base_s", None)
    backoff = getattr(manager, "refusal_backoff", None)
    if base and backoff is not None:
        # the operator's retry rule (spec.RateLimit.refusal_backoff_base_s): a
        # refusal of the same episode does not double it again
        own = (backoff(endpoint_key, float(base), float(spec.etiquette.refusal_backoff_cap_s))
               if episode_new else 0.0)
        cool = max(float(asked or 0.0), own)
        if episode_new:
            # every log line names its collection (CLAUDE.md)
            name = getattr(collection, "name", None) or spec.source_id
            print(f"[{name} warn:acquire] the origin refused us ({status}) on {endpoint_key}: "
                  f"next try in {cool:.0f} s",
                  file=sys.stderr, flush=True)
    else:
        cool = max(float(asked or 0.0), float(getattr(spec.etiquette, "refusal_cool_s", 0.0) or 0.0))
    manager.cool_down(endpoint_key, cool, f"the origin answered {status}")
    before = getattr(spec.etiquette, "before_trial", None)
    if before is not None:
        # A TRIAL ENDS AT ITS FIRST REFUSAL (operator, 2026-12-04: "After the
        # first refusal report and revert to the working logic"): the
        # endpoint's rate back to the working spec's at once — the in-flight
        # pass's next starts follow it — and the trial no longer applied
        _end_trial(collection, spec, before, manager, endpoint_key, status)
        return _FileResult(remote=f, endpoint_url=endpoint.url, status="deferred",
                           error=f"Refused ({status}): {error}"[:300])
    # AIMD's multiplicative decrease (app/acquire/aimd.py): the rate halved
    rate_of = getattr(manager, "rate_of", None)
    ctl = rate_of(endpoint_key, spec) if rate_of is not None else None
    if ctl is not None and episode_new:
        ctl.refused(hold_s=cool)
        # kept at once in the node store: another collection on this endpoint,
        # or a restart, starts at the halved rate (Architecture, #1086)
        from . import aimd as aimd_mod
        aimd_mod.save(endpoint_key, ctl)
    return _FileResult(remote=f, endpoint_url=endpoint.url, status="deferred",
                       error=f"Refused ({status}): {error}"[:300])


def _end_trial(collection, spec: AcquisitionSpec, before, manager, endpoint_key: str, status: int) -> None:
    """A trial's first refusal: reverted and reported (fetch_settings)."""
    from dataclasses import replace as _replace
    reset = getattr(manager, "reset_rate", None)
    working = _replace(spec, etiquette=before)
    ctl = reset(endpoint_key, working) if reset is not None else None
    if ctl is not None:
        ctl.restart()
    state = fetch_settings.end_trial(collection, endpoint_key, status) if collection is not None else None
    # THE PASS ENDS AT ITS UNIT, so the next one applies the working logic
    # WHOLE: a pass's connections and workers are fixed at its start, and the
    # rate alone came back — the Met's pass, 458k units, ran on at the trial's
    # 30 connections for days (2026-12-04)
    ended = _trial_passes.get(fetch_settings.trial_key(collection)) if collection is not None else None
    if ended is not None:
        ended.set()
    if state is None or state.get("reported"):
        return
    name = getattr(collection, "name", None) or spec.source_id
    ran = f" after {state['ran_s']} s" if state.get("ran_s") is not None else ""
    print(f"[{name} warn:acquire] FETCH TRIAL ENDED: the origin refused us ({status}) on "
          f"{endpoint_key}{ran} under {state.get('tried')}; reverted to the working logic: "
          f"{ctl.current() if ctl is not None else 'the spec'}/s at once, and this pass ends at "
          f"its unit, the next one on the node's connections. "
          f"State other [fetch] values to try again",
          file=sys.stderr, flush=True)
    fetch_settings.mark_reported(collection)


#: the pass each running trial runs in, by the trial's key
#: (`fetch_settings.trial_key`): its first refusal sets it, and the pass ends
#: at its unit (`_end_trial`)
_trial_passes: dict[str, threading.Event] = {}
_trial_passes_lock = threading.Lock()

#: what a pass a trial's refusal ended answers its caller, as `restart`: the
#: worker starts the fetch again (app/node/worker.py `_acquire_worker`)
TRIAL_ENDED_RESTART = "the fetch trial ended"


class _StopOr:
    """is_set() when the caller's stop or the pass's own event is. The
    caller's first: the worker's `_AnyStop` records which of ITS events
    stopped the fetch (`fired`), and a pause that came too is still read."""

    def __init__(self, stop, own: threading.Event) -> None:
        self._stop, self._own = stop, own

    def is_set(self) -> bool:
        return (self._stop is not None and self._stop.is_set()) or self._own.is_set()


def _trial_pass(collection, applied) -> threading.Event | None:
    """The event a trial's first refusal ends this pass by; None where no
    trial runs."""
    if collection is None or applied is None or not applied.tried():
        return None
    ev = threading.Event()
    with _trial_passes_lock:
        _trial_passes[fetch_settings.trial_key(collection)] = ev
    return ev


def _trial_pass_done(collection, ev: threading.Event) -> None:
    with _trial_passes_lock:
        key = fetch_settings.trial_key(collection)
        if _trial_passes.get(key) is ev:
            del _trial_passes[key]


#: corpus dir -> the units this pass's `prepare` named revised (held, changed
#: at the origin): never adopted by `_unit_fetch`, whatever is on disk
_revised_in_pass: dict[str, frozenset] = {}


def _adopt_held_unit(f: RemoteFile, collection, spec: AcquisitionSpec) -> _FileResult | None:
    """A HELD UNIT IS ADOPTED, NOT ASKED AGAIN, where its fetcher says a held
    unit is current (spec.UnitFetcher `held_is_current`), its completion mark
    is on disk and this pass's `prepare` did not name it revised (the Met,
    2026-12-03, München: its ledger restarted with the collection's
    re-create, and ~700 objects every 10 min already on disk were fetched
    again). Verified and recorded as `_adopt_one_file` does; None where it is
    not one, or its bytes do not verify (then it is fetched)."""
    uf = spec.unit_fetcher
    if uf is None or not getattr(uf, "held_is_current", False) or not uf.handles(f):
        return None
    if f.rel_path in _revised_in_pass.get(str(collection.corpus_dir), frozenset()):
        return None
    if not (collection.corpus_dir / f.rel_path).is_file():
        return None
    return _adopt_one_file(f, collection, spec)


def _adopt_lane(items: list[_WorkItem], collection, spec: AcquisitionSpec, workers: int,
                stop, apply: Callable[[list[_FileResult]], None]) -> list[_WorkItem]:
    """THE HELD UNITS ARE ADOPTED IN THEIR OWN LANE, BEFORE ANY UNIT ASKS THE
    NETWORK (München, 2026-12-04: after a first burst the Met's pass adopted
    ~150 held units a minute — 2,775 adopted and 45 fetched in 18.9 min, ~100k
    held left, ~11 h). In the one pool every thread was soon held by a unit
    that needs the origin: downloading, or waiting for its slot. A held unit
    was adopted only when one of them let go, ~62 behind each fetch: the
    counted ratio. A larger pool moves that stall, it does not remove it.

    Here nothing waits on the network: each unit `_adopt_held_unit` could take
    is tried on the pass's threads (a stat and a digest of its mark on disk)
    and recorded by `apply` as the pool records any result. What is left —
    units it could not adopt (not held, or bytes that do not verify, which
    are then fetched) and every other unit — goes on, in the pass's own
    order, to the pool that asks the origin. Where the fetcher does not say
    a held unit is current, nothing is tried: the items go on unchanged."""
    uf = spec.unit_fetcher
    if uf is None or not getattr(uf, "held_is_current", False):
        return items
    revised = _revised_in_pass.get(str(collection.corpus_dir), frozenset())
    lane = [it for it in items if it.sidecar is None and it.data is not None
            and it.data.rel_path not in revised and uf.handles(it.data)]
    if not lane:
        return items
    pass_held = getattr(uf, "pass_held", None)
    adopted: set[int] = set()

    def _try(it: _WorkItem) -> tuple[_WorkItem, _FileResult | None]:
        if pass_held is not None and pass_held(collection):
            return it, None             # held back: the pool says so, as for every unit
        try:
            return it, _adopt_held_unit(it.data, collection, spec)
        except Exception:   # noqa: BLE001 — never the pass's end: the pool tries it again
            return it, None

    def _took(got: tuple[_WorkItem, _FileResult | None]) -> None:
        it, r = got
        if r is not None:
            adopted.add(id(it))
            apply([r])
    transfer_pool.run_pool(lane, _try, _took, max_workers=workers, stop=stop)
    return [it for it in items if id(it) not in adopted]


def _unit_fetch(endpoint, f: RemoteFile, collection, spec: AcquisitionSpec,
                manager, endpoint_key: str) -> _FileResult:
    """A unit the spec's UnitFetcher serves (spec.UnitFetcher): landed whole,
    the completion mark the listing names — `f.rel_path` — last. The engine
    records the mark's row and digest; the listing's date is what the next
    pass compares (`_is_pending`). Raises as the normal path raises."""
    dest = collection.corpus_dir / f.rel_path
    # a held unit is adopted (`_adopt_held_unit`); the worker asks it before
    # the origin's slot, so this one is reached on a mirror's retry alone
    adopted = _adopt_held_unit(f, collection, spec)
    if adopted is not None:
        return adopted
    started = time.monotonic()
    try:
        moved = int(spec.unit_fetcher.fetch(endpoint, f, dest) or 0)
    except Waiting as e:
        return _FileResult(remote=f, endpoint_url=endpoint.url, status="deferred",
                            error=f"Waiting ({type(e).__name__}): {e}"[:300])
    except TransportError as e:
        status = refusal_status(spec, e)
        if status is None:
            raise
        return _refused(endpoint, f, spec, manager, endpoint_key, status, e, collection)
    elapsed = time.monotonic() - started
    manager.record_throughput(endpoint_key, moved, elapsed)
    cleared = getattr(manager, "refusal_cleared", None)
    if cleared is not None:
        cleared(endpoint_key)
    digest = checksum.digest_and_verify(dest, spec.checksums)
    return _FileResult(remote=f, endpoint_url=endpoint.url, status="fetched",
                        size=dest.stat().st_size, digest=digest, moved=moved, seconds=elapsed)


def _fetch_one_file(transport, endpoint, f: RemoteFile, collection,
                     spec: AcquisitionSpec, manager, endpoint_key: str) -> _FileResult:
    # a file listed in the update directory is requested from it (09 §9.17
    # `updatefiles-dir`); the slot, the etiquette and the budget are the
    # endpoint's own — the same host
    endpoint = updatefiles.request_endpoint(endpoint, spec, f)
    dest = collection.corpus_dir / f.rel_path
    land = _staging_target(collection, f, dest)
    part = land.with_name(land.name + ".part")
    # EVERYTHING this file does is inside the one try below: a delta, an
    # adoption or a stream that raised would make the executor's iterator
    # throw partway through and end the whole pass (2026-10-12: one read
    # timeout on one zip's Range request ended Normattiva's 7.8 GB fetch and
    # waited four hours for the next discovery — the delta ran before the try).
    try:
        # a file the origin builds on request: its own path, start to end
        if export_job.is_export(f):
            return _export_fetch(endpoint, f, collection, spec, manager, endpoint_key)
        # a unit the spec's UnitFetcher serves (several requests, whole)
        if spec.unit_fetcher is not None and spec.unit_fetcher.handles(f):
            return _unit_fetch(endpoint, f, collection, spec, manager, endpoint_key)
        # a zip the origin rebuilds in place: its own directory says what
        # moved, before any size comparison — a rebuild of the same size is
        # caught too
        delta = _zip_delta(endpoint, f, dest, spec, manager, endpoint_key)
        if delta is not None and delta is not _DELTA_DECLINED:
            return delta
        # Already there and complete? Verify and record it; move nothing. A
        # file listed without a size is complete when the origin says it is —
        # unless its own directory just said otherwise (a rebuild of the same
        # size)
        if delta is not _DELTA_DECLINED and (
                is_adoptable(collection, f) or _origin_says_complete(transport, endpoint, f, dest, spec)):
            adopted = _adopt_one_file(f, collection, spec)
            if adopted is not None:
                return adopted
        # Read at fetch time, never hoisted with the pending list: a file
        # retried within the same run would otherwise resume from a stale offset.
        resume_from = _resume_offset(part, f)
        started = time.monotonic()
        segments = _segments_for(manager, endpoint, spec, f)
        if segments > 1:
            try:
                size = transport.fetch_segments(endpoint, f, land, segments)
                _part_origin(part).unlink(missing_ok=True)
                elapsed = time.monotonic() - started
                manager.record_throughput(endpoint_key, size, elapsed)
                digest = _verified(land, dest, spec)
                if land != dest:
                    _promote(land, dest)
                return _FileResult(remote=f, endpoint_url=endpoint.url,
                                    status="fetched", size=size, digest=digest,
                                    moved=size, seconds=elapsed)
            except RangeUnsupported:
                # The origin will not serve ranges. Clear the segmented
                # scratch state — its offsets describe a layout we are
                # abandoning — and fall through to one stream.
                part.unlink(missing_ok=True)
                transport_https._sidecar_path(land).unlink(missing_ok=True)
                resume_from = 0
        size: int | None = None
        if spec.delta.mode == "zip-directory" and hasattr(transport, "fetch_ranged"):
            # an origin whose delta rests on Range serves Range: the file in
            # closed steps, each with its own timeout and retries — 2026-10-13,
            # the 1.7 GB zip the origin cut at 1.09 GB into every whole stream
            # (transport_https.fetch_ranged)
            try:
                size = transport.fetch_ranged(endpoint, f, land, resume_from)
            except RangeUnsupported:
                resume_from = part.stat().st_size if part.is_file() else 0
        if size is None:
            # A transient fault mid-stream — a read timeout, a dropped connection
            # — resumes from the bytes on disk a moment later, STREAM_ATTEMPTS
            # times, before it is this pass's failure (the next pass resumes too;
            # a fault that passes in seconds should not cost the pass).
            # The waits are backoff.py's (2026-11-14, "be gentle"): the
            # endpoint cooled down for every worker sharing it, a wait past a
            # round's hold deferring the file; each retry RESUMES from the
            # checkpointed byte on disk.
            from . import backoff
            r_ = backoff.Retry(f.rel_path, backoff.Policy.of(spec, attempts=STREAM_ATTEMPTS))
            for attempt in r_:
                if attempt:
                    resume_from = part.stat().st_size if part.is_file() else 0
                try:
                    size = transport.fetch_one(endpoint, f, land, resume_from)
                    break
                except TransportError as e:
                    if isinstance(e, (TransferAborted, RangeUnsupported, backoff.Deferred)):
                        raise
                    if not transient(str(e)):
                        raise
                    r_.episode(str(e), cause=e)
            else:
                r_.give_up()
        # One streaming pass for both digests (md5 sidecar + blake2), instead
        # of reading the whole file into memory twice.
        _part_origin(part).unlink(missing_ok=True)      # landed: its `.part` is gone
        digest = _verified(land, dest, spec)
        if land != dest:
            _promote(land, dest)
        elapsed = time.monotonic() - started
        manager.record_throughput(endpoint_key, size - resume_from, elapsed)
        return _FileResult(remote=f, endpoint_url=endpoint.url, status="fetched",
                            size=size, digest=digest,
                            moved=max(0, size - resume_from), seconds=elapsed)
    except TransferAborted as e:
        bytes_now = part.stat().st_size if part.is_file() else 0
        return _FileResult(remote=f, endpoint_url=endpoint.url, status="aborted",
                            bytes_now=bytes_now, error=str(e))
    except Exception as e:   # noqa: BLE001 - must never escape into the executor
        # Deliberately broader than (TransportError, OSError): checksum.py
        # raises ValueError on an unsupported sidecar algo, and a worker that
        # raised would make the executor's iterator throw partway through,
        # losing the results of every item after it (invariant 2).
        bytes_now = part.stat().st_size if part.is_file() else 0
        return _FileResult(remote=f, endpoint_url=endpoint.url, status="failed",
                            bytes_now=bytes_now, error=f"{type(e).__name__}: {e}{_where(e)}")


def _where(e: BaseException) -> str:
    """WHERE A CODE FAULT WAS RAISED, kept with the unit's error (2026-12-17:
    the Met's 545689 failed "RuntimeError: deque mutated during iteration",
    and nothing said where). Not for the origin's or the disk's answers
    (TransportError, OSError: their message is the fact): for any other
    exception, the innermost frame — and the innermost of this app's own,
    where they differ — appended, and the whole traceback written to stderr
    (the worker's log)."""
    if isinstance(e, (TransportError, OSError)):
        return ""
    import traceback
    frames = traceback.extract_tb(e.__traceback__)
    if not frames:
        return ""
    print("".join(traceback.format_exception(e)).rstrip(), file=sys.stderr, flush=True)

    def at(fr) -> str:
        return f"{Path(fr.filename).name}:{fr.lineno} in {fr.name}"
    last = frames[-1]
    own = next((fr for fr in reversed(frames) if "/app/" in fr.filename.replace("\\", "/")), None)
    return f" (at {at(last)}" + (f", from {at(own)}" if own is not None and own is not last else "") + ")"


def _close_fetcher(fetcher, collection) -> None:
    """A unit fetcher's `close`, for THIS collection where it takes one
    (eurlex's TREE_UNITS serves every parser-4 collection: a close without it
    ended every corpus's listing; review of abac25f1)."""
    close = getattr(fetcher, "close", None) if fetcher is not None else None
    if close is None:
        return
    import inspect
    try:
        takes = inspect.signature(close).parameters
    except (TypeError, ValueError):
        takes = {}
    if "collection" in takes:
        close(collection=collection)
    else:
        close()


def _make_worker(transport, collection, spec, manager, ranked, stop, priority):
    ready = getattr(spec.unit_fetcher, "ready", None) if spec.unit_fetcher is not None else None
    if ready is not None:
        import inspect
        try:
            takes = inspect.signature(ready).parameters
        except (TypeError, ValueError):
            takes = None                # its parameters cannot be read: not checked (review of abac25f1)
        if takes is not None and "collection" not in takes and \
                not any(p.kind is p.VAR_KEYWORD for p in takes.values()):
            # said once at the start of the pass, never a wait skipped silently
            # per unit (review of f69d4bd9)
            raise TypeError(f"{type(spec.unit_fetcher).__name__}.ready must take `collection` "
                            f"(spec.UnitFetcher): ready(f, stop, collection=...)")
    pass_held = getattr(spec.unit_fetcher, "pass_held", None) if spec.unit_fetcher is not None else None

    def _work(item: _WorkItem) -> list[_FileResult]:
        if pass_held is not None and pass_held(collection):
            return []                   # the pass is held back: nothing more is asked, nothing recorded
        # A HELD UNIT IS ADOPTED BEFORE THE ORIGIN'S SLOT (München, 2026-12-04:
        # the Met's held objects were adopted one every 2.0 s — each took the
        # slot and waited out the origin's `min_interval_s` before
        # `_unit_fetch` adopted it, asking nothing: ~115k held units, ~70 h).
        # Nothing crosses the network, so no slot, no pace, no budget
        if item.sidecar is None and item.data is not None:
            adopted = _adopt_held_unit(item.data, collection, spec)
            if adopted is not None:
                return [adopted]
        if ready is not None and item.data is not None:
            # what the unit needs first, waited for WITHOUT a slot (eurlex's
            # pipeline: its listing window); bounded and stop-aware by contract
            try:
                ready(item.data, stop, collection=collection)
            except Exception:   # noqa: BLE001 — an optional wait, never the file's failure
                pass
        # THE COLLECTION'S OWN connections ([fetch]; fetch_settings), taken
        # BEFORE the origin's slot: never a shared slot held while waiting
        own = _own_connections(collection, ranked, stop)
        if own is False:
            return []
        try:
            slot = transfer_pool.acquire_endpoint_slot(manager, ranked, spec, stop=stop, priority=priority)
        except BaseException:
            if own is not None:
                own.release()
            raise
        if slot is None:
            if own is not None:
                own.release()
            return []
        endpoint_key, endpoint, sem = slot
        if own is not None:
            # released with the origin's slot, below
            sem = _Both(sem, own)
        results: list[_FileResult] = []
        data_result: _FileResult | None = None
        try:
            with manager.bind(priority, Direction.DOWN, stop=stop, endpoint_key=endpoint_key):
                if item.sidecar is not None:
                    sidecar_result = _fetch_one_file(
                        transport, endpoint, item.sidecar, collection, spec,
                        manager, endpoint_key)
                    results.append(sidecar_result)
                    if sidecar_result.status != "fetched" and item.data is not None:
                        # Refuse to fetch-and-mark-done a data file whose
                        # verification material is missing. Previously this
                        # silently produced an UNVERIFIED fetch_done=1 row.
                        results.append(_FileResult(
                            remote=item.data, endpoint_url=endpoint.url,
                            status=sidecar_result.status,
                            error=f"sidecar {item.sidecar.rel_path} unavailable "
                                  f"({sidecar_result.error}) — refusing to record "
                                  f"an unverified fetch"))
                        return results
                if item.data is not None:
                    data_result = _fetch_one_file(
                        transport, endpoint, item.data, collection, spec,
                        manager, endpoint_key)
        finally:
            sem.release()
        if data_result is not None:
            if data_result.status == "failed" and len(ranked) > 1:
                # MIRROR FAILOVER: on a mirrored source, a transport failure
                # is more likely the mirror than the file. Mark this mirror
                # down (mirrors.DOWN_S; the next benchmark re-admits it) and
                # retry ONCE on the next-ranked mirror before recording
                # anything — so a mirror dying mid-pass costs seconds per
                # file, not a failed batch waiting for the next 6-hour pass.
                # A clean stop ('aborted') never triggers this.
                mirrors.mark_down(endpoint.url)
                retried = _retry_on_next_mirror(
                    transport, collection, spec, manager, ranked, stop,
                    priority, item.data, endpoint.url)
                if retried is not None:
                    data_result = retried
            results.append(data_result)
        return results

    return _work


class _Both:
    """The origin's slot and the collection's own, released together."""

    def __init__(self, first, second) -> None:
        self.first, self.second = first, second

    def release(self) -> None:
        try:
            self.first.release()
        finally:
            self.second.release()


def _own_connections(collection, ranked, stop):
    """The collection's own semaphore on its endpoints, acquired (stop-aware,
    a second at a time), or None where its file sets no `connections`, or
    False when a stop came first. One semaphore across the collection's
    ranked endpoints: its key is the first's, so a mirror switch cannot
    give it more."""
    # the file's (read per unit, so never the node store): a trial a refusal
    # ended is bounded by the endpoint's slots, which follow `applied`
    n = getattr(getattr(collection, "fetch", None), "connections", None)
    if not n or not ranked:
        return None
    manager = get_manager()
    sem = manager.collection_semaphore(fetch_settings.connections_key(collection, ranked[0][0]), n)
    while True:
        if sem.acquire(timeout=1.0):
            return sem
        if stop is not None and stop.is_set():
            return False


def _retry_on_next_mirror(transport, collection, spec, manager, ranked, stop,
                           priority, remote: RemoteFile, failed_url: str):
    alt = next(((k, e) for k, e in ranked
                if e.url != failed_url and not mirrors.is_down(e.url)), None)
    if alt is None:
        return None
    alt_key, alt_endpoint = alt
    sem = manager.endpoint_semaphore(alt_key,
                                     manager.endpoint_slots(alt_endpoint, spec))
    if not sem.acquire(timeout=30):
        return None
    try:
        with manager.bind(priority, Direction.DOWN, stop=stop, endpoint_key=alt_key):
            return _fetch_one_file(transport, alt_endpoint, remote, collection,
                                   spec, manager, alt_key)
    finally:
        sem.release()


def run_acquisition(con, collection, spec: AcquisitionSpec, profile: str,
                     stop: threading.Event | None = None,
                     priority: Priority = Priority.BACKFILL,
                     until: float | None = None) -> dict:
    """Idempotent and resumable (CLAUDE.md invariant 2). Raises
    LicenseAckRequiredError / DiskPreflightError before any byte moves;
    per-file failures are isolated so one stalled file doesn't abort an
    otherwise-healthy batch, matching worker.py's per-document try/except.

    RESUMABLE UNIT IS THE BYTE, NOT THE FILE. Invariant 2's literal wording is
    "SIGTERM = finish current document, commit, exit 0", but a 55 GB dump
    cannot be finished on request, so acquisition aborts mid-file instead: the
    `.part` file plus a fetch_done=0 row are truthful, and the next run resumes
    from the `.part` file's size via a Range request. Nothing is lost and
    nothing is corrupt — the deviation is in granularity only.

    Every byte moved here draws from the shared budget (invariant 5) via
    app/acquire/budget.py; workers run under a bound priority so the scheduler
    can preempt them for interactive traffic.

    THREADING CONTRACT: this function's thread owns `con` exclusively. Worker
    threads do pure network/disk/CPU work and return records; every manifest
    write (and every db.log_event) happens here, on the caller's thread.
    """
    _require_license_ack(spec, collection)
    # A PERIOD'S CUTOFF HOLDS THE FETCH of a collection whose origin replaces
    # a record in place (app/acquire/cutoff_hold.py): not started while the
    # closed period's snapshot is not made (`CutoffHold`, a deferral), and a
    # pass running at the next cutoff ends at its unit
    from . import cutoff_hold
    hold = cutoff_hold.check(collection)
    callers_stop = stop
    at_cutoff = cutoff_hold.StopAt(stop, hold.ends.timestamp()) if hold is not None else None
    if at_cutoff is not None:
        stop = at_cutoff
    # THE COLLECTION'S OWN [fetch] (app/acquire/fetch_settings.py): its
    # connections (never above the origin's), its rate, its retry delay — a
    # trial a refusal already ended applies without its values
    applied = fetch_settings.applied(collection)
    spec = fetch_settings.effective_spec(spec, applied)
    fetch_settings.trial_started(collection, applied)
    # a TRIAL's first refusal ends this pass at its unit (`_end_trial`): the
    # result says `restart`, and the next pass applies the working logic whole
    ended = _trial_pass(collection, applied)
    try:
        result = _run_applied(con, collection, spec, profile,
                              _StopOr(stop, ended) if ended is not None else stop, priority, until)
    finally:
        if ended is not None:
            _trial_pass_done(collection, ended)
    if ended is not None and ended.is_set():
        result = {**result, "restart": TRIAL_ENDED_RESTART}
    elif at_cutoff is not None and at_cutoff.passed \
            and not (callers_stop is not None and callers_stop.is_set()):
        # ENDED BY THE CUTOFF: asked again (app/node/worker.py), which is held until
        # the period's snapshot is made, and then resumes where this one stopped
        result = {**result, "restart": cutoff_hold.CUTOFF_RESTART}
    return result


def _run_applied(con, collection, spec: AcquisitionSpec, profile: str, stop,
                 priority: Priority, until: float | None) -> dict:
    """`run_acquisition` with the collection's [fetch] applied to `spec`."""
    # BULK FIRST (CLAUDE.md): an inventory may hold a collection's per-unit
    # pass back while its units come from a bulk another pass builds
    # (eurlex on parser 4: the Data Dump, `louise dev eurlex-dump`); said,
    # nothing listed, nothing asked of the origin
    held_back = getattr(spec.inventory, "held_back", None)
    why = held_back(collection) if callable(held_back) else None
    if why:
        db.log_event(con, "info", "acquire", str(why)[:400])
        return {**_no_counts(), "stopped": str(why)}
    try:
        return _run_acquisition(con, collection, spec, profile, stop, priority, until)
    except HeldBack as e:
        # BULK FIRST, from the pass itself (spec.HeldBack): a bulk the unit
        # fetcher must use first is there and cannot be used (an unreadable
        # newer dump, its build failed) — the pass ends here, said, nothing
        # asked of the origin's per-unit API; the next pass tries the bulk again
        db.log_event(con, "warn", "acquire", str(e)[:400])
        return {**_no_counts(), "fetched": int(getattr(e, "fetched", 0) or 0), "stopped": str(e)}
    except TransferAborted as e:
        # A STOP BEFORE THE POOL — in the listing, the benchmark, the index
        # resolve or the planning — is a stop, not a failure: it returns
        # what a stop inside the pool returns, a result with nothing
        # fetched, so the worker logs the pass it was (never an ERROR) and
        # `corpus add` exits cleanly. The caller's stop says why.
        return {**_no_counts(), "stopped": str(e)}


def _no_counts() -> dict:
    """Every counter a pass reports, at zero: the one shape every result
    has. A stopped multi-torrent pass once returned `{"stopped": ...}`
    alone, and `corpus add` died on `result['fetched']` (review, 2026-09-13)."""
    return {"fetched": 0, "skipped": 0, "failed": 0, "aborted": 0,
            "adopted": 0, "waiting": 0, "total": 0}


def _run_acquisition(con, collection, spec: AcquisitionSpec, profile: str,
                     stop, priority, until: float | None = None) -> dict:
    # The CLAIM covers the WHOLE pass, enumeration included, with a
    # keepalive so it cannot go stale under a long listing. It used to be
    # taken only around the transfer loop — so during gutenberg's first
    # real enumeration (~12 minutes, 2.8M entries) the Library card showed
    # a bare "fetched 0/0" with no fetching… badge (the badge reads the
    # claim) and a concurrent `corpus add` could have started a second
    # listing against the same origin.
    #
    # Bound: resolving a torrent-collection index downloads it from the
    # swarm (torrent_collection.resolve), and that wait must see the stop.
    with _listing_bound(stop, priority):
        spec = effective_spec(collection, spec, profile,   # peer plane, when the TOML says so
                              stop=stop)
    with claim_mod.acquisition_claim(con, spec.source_id, scope=_writes_under(collection)):
        keepalive = _ClaimKeepalive(collection, spec.source_id)
        keepalive.start()
        try:
            if spec.transport is Transport.TORRENT and len(spec.endpoints) > 1:
                # several torrents carrying different subsets (STATUS 5h):
                # ONE AT A TIME, in the listed order, so the first is
                # complete — and being processed — before the next starts
                from dataclasses import replace
                total: dict = _no_counts()
                for endpoint in spec.endpoints:
                    if stop is not None and stop.is_set():
                        break
                    try:
                        part = _run_acquisition_claimed(
                            con, collection, replace(spec, endpoints=(endpoint,)),
                            profile, stop, priority, until)
                    except TransferAborted as e:
                        # keep what the torrents before this one landed: the
                        # worker's post-fetch rescan keys on "fetched"
                        total["stopped"] = str(e)
                        break
                    except Exception as e:
                        # ...AND TOLD on any other way out: a mid-pass busy
                        # manifest names what landed (`e.fetched`), and the
                        # torrents before this one landed files too (the
                        # seventh read)
                        if total.get("fetched"):
                            try:
                                e.fetched = int(getattr(e, "fetched", 0) or 0) + int(total["fetched"])
                            except (AttributeError, TypeError, ValueError):
                                pass
                        raise
                    for k, v in part.items():
                        total[k] = total.get(k, 0) + v if isinstance(v, (int, float)) else v
                return total
            return _run_acquisition_claimed(con, collection, spec, profile,
                                            stop, priority, until)
        finally:
            keepalive.stop()


class _ClaimKeepalive:
    """Refreshes the acquisition claim every minute from its own thread and
    connection (SQLite connections are thread-affine), so a pass whose
    current phase produces no _apply callbacks for >5 minutes — a first
    recursive listing runs ~12 — does not lose its claim mid-flight."""

    def __init__(self, collection, source_id: str) -> None:
        self._collection = collection
        self._source_id = source_id
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name=f"acquire-claim-{source_id}")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._done.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        """ITS CLAIM MUST NOT GO STALE UNDER A LIVE PASS: a renewal that fails
        (the manifest busy past its timeout) or a connection that does not
        open is asked again at the next tick — one of either ended this thread
        for the rest of the pass, and the claim read stale under a live fetch
        (the reads of 2026-11-26). With it alive, a live pass's claim is taken
        over only where its manifest refused every write for STALE_AFTER_SECONDS
        — and then the pass's own writes fail first and end it (its `_apply`
        renews too), so no stop for a lost claim is needed here; the standard
        alternative, an flock the kernel drops with its holder, is in claim.py."""
        from ..store import db as _db
        con = None
        try:
            last = time.time()
            while not self._done.wait(30):
                try:
                    if con is None:
                        con = _db.connect(self._collection)
                    last = claim_mod.refresh_claim(con, self._source_id, last)
                except Exception:   # noqa: BLE001 — never the keepalive: asked again at the next tick
                    continue
        finally:
            if con is not None:
                con.close()


def _clear_refusals(con, spec: AcquisitionSpec) -> int:
    """Rows of this source whose error is one of the spec's refusal statuses
    (written so before a refusal was a deferral): error cleared, retries
    reset, so the next pass offers them as pending. Said as one event; the
    count returned. Nothing for a spec that declares no refusal status."""
    statuses = tuple(getattr(spec.etiquette, "refusal_statuses", ()) or ())
    if not statuses:
        return 0
    rows = con.execute("SELECT rel_path, error FROM fetch_files WHERE source_id=? AND fetch_done=0 "
                       "AND error IS NOT NULL", (spec.source_id,)).fetchall()
    paths = [r["rel_path"] for r in rows if refusal_status(spec, r["error"]) is not None]
    for i in range(0, len(paths), 500):
        chunk = paths[i:i + 500]
        con.execute(f"UPDATE fetch_files SET error=NULL, retries=0 WHERE source_id=? AND rel_path IN "
                    f"({','.join('?' * len(chunk))})", (spec.source_id, *chunk))
    if paths:
        con.commit()
        db.log_event(con, "info", "acquire", f"{len(paths):,} file(s) the origin refused earlier "
                                             f"(HTTP {'/'.join(map(str, statuses))}) are pending again: "
                                             f"a refusal is a deferral, never an error")
    return len(paths)


def _run_acquisition_claimed(con, collection, spec: AcquisitionSpec, profile: str,
                              stop, priority, until: float | None = None) -> dict:
    # Mirrored sources: benchmark FIRST — it is the structure gate and it
    # decides which single mirror the (expensive) listing runs against.
    endpoints = list(spec.endpoints)
    if spec.probe_file and len(endpoints) > 1:
        try:
            # bound, so the probe's own fetch sees the stop (mirrors._probe_once)
            with _listing_bound(stop, priority):
                mirrors.benchmark(con, spec, stop=stop)
        except TransferAborted:
            raise                   # the stop, not a broken benchmark
        except Exception as e:   # noqa: BLE001 — a broken benchmark must not stop a fetch
            db.log_event(con, "warn", "acquire",
                         f"mirror benchmark failed ({e}); using last known order")
        endpoints = mirrors.seed_order(con, spec)

    # THE REPAIR (München, 2026-11-30): rows a refusal status wrote as errors
    # before refusals were deferrals are pending again, their retries reset
    _clear_refusals(con, spec)
    files = _list_and_filter(spec, profile, getattr(collection, "snapshot", None),
                             endpoints=endpoints,
                             extras_selected=getattr(collection, "extras", ()),
                             stop=stop, priority=priority, until=until, collection=collection)
    _stop_check(stop, "after listing")
    planning_from = time.monotonic()
    # what the inventory found worth saying (spec.Inventory `reports`: an
    # expression the origin's changelog reports deleted, never removed here)
    # — said as events, with the collection's name
    reports = getattr(spec.inventory, "reports", None)
    for note in (reports() if reports is not None else ()):
        db.log_event(con, "warn", "acquire", str(note)[:400])
    plan = _plan_from_files(con, collection, spec, files)
    # the per-file planning passes scale with the listing and are not
    # measured; a stop that arrived during them is honoured here, before
    # anything is recorded
    _stop_check(stop, "after planning")
    # The SOURCE's own file count, recorded the moment it is known. The
    # fetch loop below streams — fetch_files rows appear per file as each
    # is processed — so during a long pass done==total at every instant and
    # the Library card had no honest denominator ("1414/1414" while the
    # origin held 1,447). This is a cached observation, not desired state
    # (invariant 10): each pass overwrites it with what the origin said,
    # scoped to the profile actually being fetched.
    # DOCUMENT total, where the layout makes it knowable from the listing
    # alone: for one-dir-per-doc every distinct top directory is one
    # document, so "fetched" can be reported in the same unit parsed/
    # indexed use. Container layouts (pubmed's gz, wikipedia's dumps,
    # wikivec's parquet) cannot know document counts before unpacking —
    # the card says "compressed containers" instead of implying files are
    # documents.
    louise_files = [f for f in files if not f.extra]
    extra_files = [f for f in files if f.extra]
    docs_total = None
    if spec.layout == "one-dir-per-doc":
        docs_total = len({f.rel_path.split("/", 1)[0]
                          for f in louise_files if "/" in f.rel_path})
    elif spec.layout == "one-file-per-doc":
        docs_total = len(louise_files)
    elif spec.docs_by_leaf_dir:
        docs_total = len({f.rel_path.rsplit("/", 1)[0]
                          for f in louise_files if "/" in f.rel_path})
    db.set_control(con, LISTING_KEY, json.dumps({
        "files_total": len(louise_files),
        "bytes_total": sum(f.size or 0 for f in louise_files),
        "docs_total": docs_total, "layout": spec.layout,
        # extras counted apart, always: local-only data must never inflate
        # the Louise totals the counters and the p2p plane reason about
        "extra_files_total": len(extra_files),
        "extra_bytes_total": sum(f.size or 0 for f in extra_files),
        "profile": profile, "ts": int(time.time())}))
    # Preflight against the spec's declared estimate (deliverable's literal
    # "disk preflight vs estimated_bytes") when the profile has one; falls
    # back to the precise listing-derived pending-bytes sum otherwise.
    declared = estimated_bytes_for(spec, profile)
    needed = plan.bytes_pending if declared is None else declared
    free = shutil.disk_usage(collection.corpus_dir).free
    if free < needed * _DISK_HEADROOM:
        raise DiskPreflightError(
            f"{spec.source_id}: need ~{needed} bytes free (profile {profile!r}), "
            f"only {free} available at {collection.corpus_dir} — refusing (never half-fill)")

    # The delta gate runs once, here, rather than per file inside the loop:
    # nothing between this point and fetch time mutates fetch_files except this
    # thread. (Cross-process overlap is prevented by the caller's claim; see
    # app/acquire/claim.py.)
    # a file whose last attempt failed waits out its backoff (RETRY_BACKOFF_S); it is counted, not tried
    pending, waiting = _pending_and_waiting(con, spec, files)
    pending -= waiting
    skipped = len(files) - len(pending) - len(waiting)
    # ASK THE ORIGIN AGAIN (app/rage/ask_again.py; operator, 2026-12-10): a
    # request names this pass — every unit held back is asked once, whatever
    # its rule, and ONCE PER PRESS: what a pass under the same request asked
    # before it stopped (`ask_again.asked_under`) keeps its usual rule here.
    # The backoff first: its files are tried now
    again = ask_again.pending(con)
    again_before = ask_again.asked_under(con, again)
    again_backoff: set[str] = set()
    if again is not None:
        again_backoff = set(waiting) - again_before
        pending |= again_backoff
        waiting -= again_backoff
    # the DEGRADED units (app/rage/degraded.py): a held unit kept without the
    # parts its origin did not give is asked as if its origin had changed.
    # Looked up BEFORE `prepare`, and handed to it with the pass's pending
    # units, so a bulk that holds them is built in first — bulk first (review
    # of 44a0ec9c, B2: Cellar's prepare builds a newer Data Dump only for the
    # languages it is handed; a language whose only units in the pass were
    # degraded ones went to Cellar's API with its newer dump unused). A
    # fetcher that still owes RAGE marks (Cellar: its record of 2026-11-28 to
    # 11-30) writes them first (`carry_degraded`, optional)
    again_degraded: set[str] = set()
    again_look_s = 0.0
    if again is not None and spec.unit_fetcher is not None:
        look_from = time.monotonic()
        uf = spec.unit_fetcher
        carry = getattr(uf, "carry_degraded", None)
        if carry is not None:
            try:
                carry(collection)
            except Exception as e:   # noqa: BLE001 — the marks already written are asked all the same
                db.log_event(con, "warn", "acquire",
                             f"the fetcher's older degraded marks not carried: {type(e).__name__}: {e}"[:400])
        again_degraded = ask_again.degraded_among(
            collection.corpus_dir, [f.rel_path for f in files if f.rel_path not in pending
                                    and f.rel_path not in again_before and uf.handles(f)])
        again_look_s = time.monotonic() - look_from
        if again_degraded:
            pending |= again_degraded
            skipped -= len(again_degraded)
    # a unit fetcher that serves the pass from a BULK decides here, knowing
    # what the pass has to fetch (06 §6.2, bulk first: "relevant" is the
    # share of the requests the bulk would answer); optional, and a failure
    # leaves the pass to the transport — EXCEPT a stop, and a bulk that must
    # be used first and cannot (spec.HeldBack; review 2026-11-21, Q6): both
    # end the pass before the origin is asked anything. It runs under the
    # pass's stop, bound as a listing's is, so a long build reads it (Q7)
    prepare = getattr(spec.unit_fetcher, "prepare", None) if spec.unit_fetcher is not None else None
    _revised_in_pass[str(collection.corpus_dir)] = frozenset()      # this pass's own, below
    ask_again.end(collection.corpus_dir)                             # likewise
    prepare_from = time.monotonic()
    if prepare is not None:
        try:
            # its answer: held files the bulk shows the origin revised in place
            # (NeuRIS, 2026-11-15: the same path, new content), fetched in this pass
            with _listing_bound(stop, priority):
                revised = prepare(files, [f for f in files if f.rel_path in pending], collection, endpoints[0])
            listed = {f.rel_path for f in files}
            # the units the origin revised: fetched again, never adopted (`_unit_fetch`)
            _revised_in_pass[str(collection.corpus_dir)] = frozenset(p for p in (revised or ()) if p in listed)
            more = {p for p in (revised or ()) if p in listed} - pending
            if more:
                pending |= more
                skipped -= len(more)
        except (TransferAborted, HeldBack):
            _close_fetcher(spec.unit_fetcher, collection)   # what it opened for the pass, let go with it
            raise
        except Exception as e:   # noqa: BLE001 — an optimisation of the pass, never its failure
            db.log_event(con, "warn", "acquire", f"bulk transport not prepared: {type(e).__name__}: {e}"[:400])
            # A FAILED PREPARE ADOPTS NOTHING (Architecture's review of #1323,
            # B5): where a held unit is current unless `prepare` names it
            # revised, its silence is no answer — every held unit would be
            # recorded current, a revised one stale, every check green. So
            # every listed unit counts as revised in this pass: the pending
            # ones are fetched, never adopted (more traffic, never a wrong record)
            if getattr(spec.unit_fetcher, "held_is_current", False):
                _revised_in_pass[str(collection.corpus_dir)] = frozenset(f.rel_path for f in files)
    revised_n = len(_revised_in_pass.get(str(collection.corpus_dir), ()))
    # the degraded units asked again (above) are never adopted from disk
    # (`_revised_in_pass`), and their fetcher is told (`ask_again.asked`), so
    # it does not answer them from what it holds
    if again_degraded:
        key = str(collection.corpus_dir)
        _revised_in_pass[key] = _revised_in_pass.get(key, frozenset()) | frozenset(again_degraded)
        ask_again.begin(collection.corpus_dir, again_degraded)
    # WHAT THE ORIGIN SAID IT DOES NOT SERVE (spec.UnitFetcher `unserved`,
    # optional; the operator, 2026-12-05: the Met's objects its API answers
    # 404 for are asked again only when its CSV shows them changed): left out
    # of the pass, counted. Its failure asks them again — never a stop
    unserved_fn = getattr(spec.unit_fetcher, "unserved", None) if spec.unit_fetcher is not None else None
    unserved_n = 0
    again_unserved: set[str] = set()
    if unserved_fn is not None:
        try:
            out = set(unserved_fn([f for f in files if f.rel_path in pending or f.rel_path in waiting],
                                  collection) or ())
            out -= _revised_in_pass.get(str(collection.corpus_dir), frozenset())
            out &= pending | waiting
            if again is not None:
                # ASKED AGAIN: counted, left in the pass — but for what a pass
                # under the same request asked already (its usual rule)
                again_unserved = (out - again_before) & pending
                out &= again_before
            pending -= out
            waiting -= out
            unserved_n = len(out)
        except Exception as e:   # noqa: BLE001 — asked again is the safe side
            db.log_event(con, "warn", "acquire",
                         f"what the origin does not serve not read: {type(e).__name__}: {e} — "
                         f"asked again in this pass"[:400])
    # THE PLANNING SAYS WHAT IT TOOK (2026-12-04, the Met: 9.5 minutes between
    # its listing and its pool, said by nothing): the per-file passes and the
    # fetcher's preparation, timed apart
    again_owed = again_backoff | again_degraded | again_unserved
    db.log_event(con, "info", "acquire",
                 f"planned: {len(files):,} listed — {len(pending):,} to fetch ({revised_n:,} revised by the "
                 f"origin), {len(waiting):,} waiting out a backoff, "
                 + (f"{unserved_n:,} the origin does not serve (asked again when its bulk shows them "
                    f"changed), " if unserved_fn is not None and again is None else "")
                 + f"{skipped:,} current; the per-file checks "
                 f"{prepare_from - planning_from:.1f} s"
                 + (f", the fetcher's preparation {time.monotonic() - prepare_from:.1f} s" if prepare else ""))
    if again is not None:
        db.log_event(con, "info", "acquire",
                     f"asking the origin again what was held back ({ask_again.said(again)}): "
                     f"{len(again_degraded):,} degraded unit(s), {len(again_unserved):,} it said it does not "
                     f"serve, {len(again_backoff):,} waiting out a backoff — {len(again_owed):,} in this pass"
                     + (f"; {len(again_before):,} asked under it by a pass that stopped, not asked again"
                        if again_before else "")
                     + (f"; the degraded marks looked up in {again_look_s:.1f} s" if spec.unit_fetcher else ""))
    items = _build_work_items(files, pending, spec)
    # THE DAILY CAP (the collection's [fetch] max_requests_per_day): the pass
    # takes what is left of today's requests; the rest stays pending for the
    # next day — deferred, nothing written
    cap = getattr(getattr(collection, "fetch", None), "max_requests_per_day", None)
    reserved = 0
    if cap is not None:
        left = cap - fetch_settings.used_today(con)
        kept, cost = fetch_settings.reserve(
            con, items, lambda it: (it.data is not None) + (it.sidecar is not None), cap)
        reserved = cost
        if len(kept) < len(items):
            db.log_event(con, "info", "acquire",
                         f"{len(items) - len(kept):,} file(s) wait for tomorrow (UTC): the collection's "
                         f"max_requests_per_day {cap:,} is reached ({cap - max(0, left):,} used today, "
                         f"{cost:,} planned now)")
        items = kept
    # A UNIT FETCHER MAY ORDER THE PASS (spec.UnitFetcher `sort_key`, optional;
    # eurlex's pipeline: its units in the order their listing windows come)
    order = getattr(spec.unit_fetcher, "sort_key", None) if spec.unit_fetcher is not None else None
    if order is not None:
        items.sort(key=lambda it: order(it.data if it.data is not None else it.sidecar))

    manager = get_manager()
    transport = REGISTRY[spec.transport]
    # seeded from the benchmark's persisted ranking (a restart starts with
    # the last winner); the manager's EWMA re-ranks live within the pass:
    # measured beats benchmarked beats declared
    ranked = manager.rank_endpoints([(e.url, e) for e in endpoints])
    # THE RATE FOUND, the node's (app/acquire/aimd.py): the manager seeds a
    # controller from the node store when it first makes it; its increase
    # counts from this pass's start, never over the idle time before it
    from . import aimd as aimd_mod
    for e in endpoints:
        # made again where this pass's pin differs (a collection's
        # `[fetch] requests_per_second` set, changed or its trial ended)
        reset = getattr(manager, "reset_rate", None)
        ctl = reset(e.url, spec) if reset is not None else manager.rate_of(e.url, spec)
        if ctl is not None:
            ctl.restart()
    counters = {"fetched": 0, "failed": 0, "aborted": 0, "adopted": 0, "deferred": 0}
    claim_ts = [time.time()]
    # what the units asked again answered: the degraded ones given whole
    # (their mark cleared) or still not, the others fetched or failed again
    again_got = {"whole": 0, "still": 0, "fetched": 0, "failed": 0}
    again_asked: set[str] = set()       # asked in this pass (a stop records them)

    def _apply(results: list[_FileResult]) -> None:
        # Runs on THIS thread (see run_pool's contract), so touching `con` is
        # safe. Refreshing here keeps a long run's claim from going stale
        # under it without needing a separate timer thread.
        claim_ts[0] = claim_mod.refresh_claim(con, spec.source_id, claim_ts[0])
        for r in results:
            if r.status == "fetched":
                dest = collection.corpus_dir / r.remote.rel_path
                _upsert_fetched(con, spec.source_id, r.remote, r.endpoint_url, str(dest),
                                 r.size, r.digest, profile)
                # Per FILE, not per run: a 1,450-shard fetch would otherwise
                # produce its first measurement only when the whole thing
                # finished. Adopted files record nothing — no bytes crossed
                # the network, and counting them would report an infinite
                # download speed (stats.record_fetch also guards this).
                if not r.adopted:
                    stats.recorder().record_fetch(
                        collection.name, seconds=r.seconds, bytes_moved=r.moved)
            elif r.status == "aborted":
                _upsert_aborted(con, spec.source_id, r.remote, r.endpoint_url,
                                 r.bytes_now, profile)
            elif r.status == "deferred" and (r.error or "").startswith("Refused ("):
                # the origin refused US: the row left as it was, counted and
                # said once a pass below (a burst is the pass's, not a unit's)
                counters["refused_units"] = counters.get("refused_units", 0) + 1
                counters.setdefault("refused_why", r.error)
            elif r.status == "deferred" and (r.error or "").startswith("Waiting ("):
                # a unit that WAITS (spec.Waiting): counted, said once a pass
                # below, not one event a unit (review of 13743848, 3: ~100k)
                counters["waiting_units"] = counters.get("waiting_units", 0) + 1
            elif r.status == "deferred":
                # nothing is known about the file this pass (its directory
                # could not be read): the row is left exactly as it was, the
                # copy on disk stands, the next pass asks again — SAID, so
                # that two files with no row and a "skipped" count are not a
                # riddle (2026-10-13)
                db.log_event(con, "warn", "acquire",
                             f"{r.remote.rel_path}: deferred, the copy on disk stands — {r.error}")
            else:
                _upsert_failed(con, spec.source_id, r.remote, r.endpoint_url,
                                r.bytes_now, profile, r.error or "unknown error")
                if r.error and "sidecar mismatch" in r.error:
                    # A checksum failure can mean the DATA is bad — but also
                    # that the local SIDECAR is stale or corrupt, in which
                    # case a clean re-download "mismatches" forever (observed
                    # live: identical wrong digest on every retry). Invalidate
                    # BOTH sides so the next attempt re-fetches the pair.
                    dest = collection.corpus_dir / r.remote.rel_path
                    dest.unlink(missing_ok=True)
                    # and the copy that failed, where it landed in STAGING
                    # (2026-12-23: pubmed26n1775.xml.gz's 95,875,960 wrong
                    # bytes stayed in /data/staging after its mismatch)
                    staged = _staged_path(collection, r.remote)
                    if staged is not None:
                        staged.unlink(missing_ok=True)
                    if spec.checksums.kind == "sidecar" and spec.checksums.sidecar_suffix:
                        sidecar_rel = r.remote.rel_path + spec.checksums.sidecar_suffix
                        (collection.corpus_dir / sidecar_rel).unlink(missing_ok=True)
                        con.execute(
                            "UPDATE fetch_files SET fetch_done=0, error=NULL "
                            "WHERE source_id=? AND rel_path=?",
                            (spec.source_id, sidecar_rel))
            counters[r.status] += 1
            if again_owed and r.remote.rel_path in again_owed and r.status in ("fetched", "failed"):
                again_owed.discard(r.remote.rel_path)
                again_asked.add(r.remote.rel_path)
                if r.remote.rel_path in again_degraded and r.status == "fetched":
                    marked = rage_degraded.is_degraded(collection.corpus_dir / r.remote.rel_path)
                    again_got["still" if marked else "whole"] += 1
                else:
                    again_got[r.status] += 1
            if r.adopted:
                # counted INSIDE 'fetched' as well: an adopted file is
                # fetch_done=1 with a verified digest, indistinguishable
                # downstream from a downloaded one. This is the extra
                # detail of how it got there, not a fourth outcome.
                counters["adopted"] += 1
        # why a zip's delta declined or deferred, as events: the list was a
        # module-level note nobody printed (2026-10-13)
        while _zip_delta_fallbacks:
            db.log_event(con, "warn", "acquire", "zip delta: " + _zip_delta_fallbacks.pop(0))
        _unit_reports(con, spec, last_report)
        _pass_progress(con, counters, len(items), last_progress)

    last_report = [time.monotonic()]
    last_progress = [time.monotonic()]
    # a collection's own `[fetch] connections` may ask more than the node's
    # pool: as many workers as its connections (the endpoint's slots still bound them)
    own = int(getattr(spec.etiquette, "connections", None) or 0) if spec.etiquette is not None else 0
    workers = min(max(manager.platform.transfer.workers, own), max(1, len(items)))
    pass_held = getattr(spec.unit_fetcher, "pass_held", None) if spec.unit_fetcher is not None else None
    # the claim is already held by run_acquisition, covering the whole pass
    try:
        asked = _adopt_lane(items, collection, spec, workers, stop, _apply)
        transfer_pool.run_pool(
            asked,
            _make_worker(transport, collection, spec, manager, ranked, stop, priority),
            _apply, max_workers=workers, stop=stop)
    except sqlite3.OperationalError as e:
        # the manifest busy mid-pass: the caller retries the fetch; what landed
        # before is told, so its scan is asked (app/node/worker.py)
        e.fetched = counters["fetched"]
        raise
    finally:
        if prepare is not None:
            # what it opened for the pass (a bulk's index, a listing running
            # beside it) is let go with it, however the pool ended (review of
            # b797db0e: a busy manifest's retry ran a second listing beside the first)
            try:
                _close_fetcher(spec.unit_fetcher, collection)
            except Exception as e:  # noqa: BLE001 — never masks the pool's own exception
                db.log_event(con, "warn", "acquire", f"the unit fetcher's close failed: {e}"[:400])
        ask_again.end(collection.corpus_dir)
    # A UNIT FETCHER THAT HELD THE PASS BACK MID-PASS (spec.UnitFetcher
    # `pass_held(collection)`, optional; eurlex: a local fault in the listing
    # running beside the fetch) ends it as prepare's HeldBack does, carrying
    # what landed before it so its scan is asked (review of 0225f33f)
    why = pass_held(collection) if pass_held is not None else None
    if why:
        if again is not None:
            ask_again.record_asked(con, again, again_asked)     # held back: the request stands
        e = HeldBack(why)
        e.fetched = counters["fetched"]
        raise e

    _unit_reports(con, spec, last_report, final=True)
    for e in endpoints:
        ctl = manager.rate_of(e.url)
        if ctl is not None:
            aimd_mod.save(e.url, ctl)
    if cap is not None:
        # the requests this pass started: every file that went to the network;
        # what it reserved and did not start is given back
        started = counters["fetched"] - counters["adopted"] + counters["failed"] + counters["aborted"] \
            + counters.get("refused_units", 0)
        fetch_settings.give_back(con, reserved - started)
    if counters.get("waiting_units"):
        db.log_event(con, "info", "acquire",
                     f"{counters['waiting_units']} unit(s) wait for what the pass could not do first "
                     f"(their listing): nothing asked of the origin; each due again when its "
                     f"wait (60 s to 2 h) ends")
    if counters.get("refused_units"):
        db.log_event(con, "warn", "acquire",
                     f"the origin refused {counters['refused_units']:,} unit(s) "
                     f"({counters.get('refused_why', '')[:160]}): deferred, nothing written; its "
                     f"endpoint cooled down, so the pass started no further unit on it")
    if again is not None and stop is not None and stop.is_set():
        # STOPPED (review of 44a0ec9c, B1: the pool returns normally on a stop,
        # having only stopped starting units): the request stands, what this
        # pass asked is recorded, and the next pass asks the rest
        ask_again.record_asked(con, again, again_asked)
        db.log_event(con, "info", "acquire",
                     f"asking the origin again ({ask_again.said(again)}) stopped before the pass's end: "
                     f"{again_got['whole']:,} degraded unit(s) now whole, {again_got['still']:,} still not, "
                     f"{again_got['fetched']:,} other unit(s) fetched, {again_got['failed']:,} failed again; "
                     f"the request stands — the next pass asks the {len(again_owed):,} not asked yet")
    elif again is not None:
        # the request is this pass's, and the pass ran to its end: cleared
        # (unless a newer one replaced it meanwhile — the next pass's)
        ask_again.settle(con, again)
        db.log_event(con, "info", "acquire",
                     f"asked the origin again ({ask_again.said(again)}): "
                     f"{again_got['whole']:,} degraded unit(s) now whole, {again_got['still']:,} still not, "
                     f"{again_got['fetched']:,} other unit(s) fetched, {again_got['failed']:,} failed again"
                     + (f"; {len(again_owed):,} could not be asked in this pass (the origin refused us, "
                        f"the day's request cap, or a unit waiting for its listing) and keep their usual "
                        f"rule — ask again to try them once more" if again_owed else ""))
    # a deferred file (its directory unread this pass) is skipped: nothing
    # moved, nothing recorded, the copy stands — not a failure of the file
    return {"fetched": counters["fetched"], "skipped": skipped + counters["deferred"],
            "failed": counters["failed"], "aborted": counters["aborted"],
            "adopted": counters["adopted"], "waiting": len(waiting), "total": len(files),
            **({"refused": counters["refused_units"]} if counters.get("refused_units") else {}),
            # the files of directories unread this pass, apart from the ones
            # already held: a pass with any did not see the origin whole
            # (`worker_acquire.fetched_whole`)
            **({"deferred": counters["deferred"]} if counters["deferred"] else {})}
