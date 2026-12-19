"""Serving a collection's members from the SHARD (04 §4.3; 09 §9.16) —
migration step 9b.

The worker serves and announces every member of the current snapshot of
every public collection it holds IN USE whose file says `share = true`
(07 §7.8; 03 §3.6: a copy in quarantine is not announced and not served),
through the seeder it already runs for published corpora
(app/acquire/seeding.py). One torrent per member file, laid out as
libtorrent wants it — `state/share/<snapshot>/<member>/<path>`, a hard
link to the SHARD's file (the SHARD is immutable once promoted) — and built
by libtorrent from the file; it is REFUSED when the infohash libtorrent
computes differs from the one 09 §9.16's info dictionary gives for the
snapshot's (path, length, root): a file that is not what the snapshot says
it is is not served. Every served snapshot is announced under its
collection key and its lineage key, and under its swarm key with the
swarm's port (04 §4.2), through the session's DHT; a member torrent is
never announced by its own infohash (app/acquire/seeding.py).

A `hold` command never opens a port (07 §7.4): `share <collection>` only
writes the desired state, `share = true` in the collection's file, and
the worker does the rest at its next beat.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from app.store import db
from app.hold import shard as shard_mod, snapshot as sn
from app.hold.codex import lineage_id as _lineage_id
from app.share import members as mem

SHARE_DIR = "share"                   # under the collection's state/
TORRENTS_DIR = "torrents"
CONTROL_KEY = "share_served"          # per collection: what the worker publishes now
#: per collection: the entries a STOP withdrew, their .torrent files kept, so
#: serving again builds no torrent it built before (`publish`'s `previous`)
WITHDRAWN_KEY = "share_withdrawn"
ANNOUNCE_EVERY_S = 15 * 60            # a DHT announcement lives about that long
_last_announce: dict[bytes, float] = {}
#: the held bundles are listed for a change at most this often per collection
BUNDLE_SCAN_S = 60.0
_last_bundle_scan: dict[str, float] = {}


def current_snapshot(shard_dir: Path) -> sn.Snapshot | None:
    """The newest snapshot in the SHARD's chain, by id — `YYYY-MM` and
    `YYYY-Www` each sort as text within their cadence (02 §2.2).

    ONE LOAD PER FILE, SHARED (2026-11-08). A snapshot is immutable once
    written, and every background thread of the worker asked for it on
    every beat — the seeder's sync, the digest's entries, the share fetch,
    the index maintainer — each loading it anew: pubmed's 2026-08 is 709 MB,
    hashed whole on every load (1.2 s; three threads at once on the node,
    py-spy). Now the file is loaded once per physical identity (path, inode,
    size, mtime_ns) by `_shared`, a single flight: callers arriving during
    the load wait for it. Each caller gets its own VIEW of the shared
    header (shards, relations, files, hash): a delta it reads is parsed
    into its view and leaves with it, never held by the cache (a first
    delta is ~2.8 GB as strings for 40 M uids, measured; LazyDelta).

    THE BOUNDS ARE SHARED WITH THE HEADER (2026-11-16). A view shares
    the header's `__dict__` entries only where they exist before the copy
    (a shallow copy). `Snapshot._keyed`'s cache was created on each view
    instead, so every view re-keyed and sorted every part's bounds. The
    embed pool takes a view per document (`possession.holding`): wikipedia's
    26,551 parts took 35–60 ms a document of pure Python, and its pool held
    the GIL 57.8 s of 60 while the embed lanes got 0.5 % and the card idled
    (py-spy --gil, München; docs/notes/vega-batch.md §6). The cache now lives
    on the shared header, made before the copy, so one view's keying serves
    every other's. The keyed list is a pure function of the immutable
    shards and the order, so two threads filling one key at once write the
    same value."""
    snap = _shared(shard_dir)
    if snap is None or not isinstance(snap.delta, sn.LazyDelta):
        return snap
    import copy
    snap.__dict__.setdefault("_keyed_cache", {})  # shared by every view (above)
    view = copy.copy(snap)                       # the header shared, the hash with it
    object.__setattr__(view, "delta", snap.delta.fresh())
    return view


#: shard tree -> (newest snapshot file, its stamp, the Snapshot: its header,
#: the delta never read in it)
_SNAPS: "OrderedDict[str, tuple[str, tuple[int, int, int, int], sn.Snapshot]]" = OrderedDict()
_SNAPS_MAX = 32
_snaps_lock = threading.Lock()
#: (shard tree, file, stamp) -> the lock its one loader holds (single flight)
_loading: dict[tuple, threading.Lock] = {}


def _newest(shard_dir: Path) -> tuple[Path, tuple[int, int, int, int]] | None:
    d = Path(shard_dir) / "snapshots"
    try:
        ids = sorted(p.name[:-5] for p in d.glob("*.json") if not p.name.endswith(".sig.json"))
        if not ids:
            return None
        path = d / f"{ids[-1]}.json"
        st = path.stat()
    except OSError:
        return None
    return path, (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)   # `cursor.full_stat`


def _held(key: str, path: Path, stamp) -> sn.Snapshot | None:
    with _snaps_lock:
        hit = _SNAPS.get(key)
        if hit is not None and _covers(hit, path, stamp):
            _SNAPS.move_to_end(key)
            return hit[2]
    return None


def _covers(entry, path: Path, stamp) -> bool:
    """The entry answers for a caller that stat-ed `path` at `stamp`: the
    same stamp, or the same file (path, inode) stat-ed LATER by the loader —
    the caller's stat was taken before a re-stamp, and loading what it saw
    would put an older entry over a newer one, and the next caller would
    load the newer again (measured: 5–7 loads for 3 re-stamps)."""
    held_path, (ino, size, mtime, _ctime), _snap = entry
    return held_path == str(path) and (entry[1] == stamp or (ino == stamp[0] and mtime > stamp[2]))


def _shared(shard_dir: Path) -> sn.Snapshot | None:
    """The newest snapshot, loaded once while the newest file stays the same
    file — one entry per SHARD tree, a newer file replacing it — and by ONE
    caller at a time per file (the standard single-flight pattern: a lock per
    key; Go's `singleflight`). A file not in canonical form is parsed whole,
    delta included, and so is never kept."""
    found = _newest(shard_dir)
    if found is None:
        return None
    path, stamp = found
    key = str(Path(shard_dir))
    snap = _held(key, path, stamp)
    if snap is not None:
        return snap
    flight = (key, str(path), stamp)
    with _snaps_lock:
        lock = _loading.setdefault(flight, threading.Lock())
    try:
        with lock:
            snap = _held(key, path, stamp)
            if snap is not None:
                return snap
            snap = sn.load(path)
            if isinstance(snap.delta, sn.LazyDelta):
                with _snaps_lock:
                    held = _SNAPS.get(key)
                    if held is None or not _covers(held, path, stamp):   # never a newer one replaced
                        _SNAPS[key] = (str(path), stamp, snap)
                    _SNAPS.move_to_end(key)
                    while len(_SNAPS) > _SNAPS_MAX:
                        _SNAPS.popitem(last=False)
            return snap
    finally:
        with _snaps_lock:
            if _loading.get(flight) is lock:
                del _loading[flight]


def cached_snapshot(shard_dir: Path) -> sn.Snapshot | None:
    """`current_snapshot` for the SEARCH path: the shared snapshot itself,
    loaded once while the newest file stays the same file (path, inode,
    size, mtime): a search loaded it three times (München, 2026-10-22:
    25 ms a search). Its readers use the shards, never the delta, which the
    shared Snapshot would keep in memory once read (pubmed's first delta is
    4.3 GB as strings, LazyDelta) — a reader that needs the delta takes
    `current_snapshot`."""
    return _shared(shard_dir)


def _lt():
    from app.acquire.transport_torrent import _lt
    return _lt()


def _place(share_root: Path, snapshot_id: str, member: str, rel_path: str,
           target: Path) -> Path:
    """`<state>/share/<snapshot>/<member>/<rel_path>`, a SYMBOLIC link to
    the SHARD's file: the seed reads the file where it lies, by its path,
    and removing the share tree removes only the links (never a hard link:
    operator, 2026-11-27, app/format/file_copy.py). libtorrent opens the path, so
    it reads through the link; a file the SHARD no longer holds is a
    dangling link, which `publish`'s `is_file` check refuses."""
    link = share_root / snapshot_id / member / rel_path
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(Path(target).resolve())
    return share_root / snapshot_id / member


def bundles_fingerprint(state_dir: Path, space: "str | tuple[str, ...] | None") -> str | None:
    """The set of whole bundles held for the space — or every admitted
    segment (A1f) — as one hash over their directory names (09 §9.7: the
    name is the bundle id): what `sync` compares with the published set. A
    listing and stats, never a hash of a file. None without a space."""
    if not space:
        return None
    import hashlib
    spaces = (space,) if isinstance(space, str) else tuple(space)
    names = "\n".join(d.name for s in spaces for d in mem.bundle_dirs(Path(state_dir), s))
    return "sha256:" + hashlib.sha256(names.encode("utf-8")).hexdigest()


def build_torrent(member_dir: Path, torrent: mem.Torrent, out_dir: Path) -> Path | None:
    """THE SNAPSHOT'S OWN TORRENT of the member's one file, written beside
    the others; None when the file is not what the snapshot says (its
    length, or its pieces root, differs).

    libtorrent hashes the file (its pieces root and piece layers, which do
    not depend on the torrent's name), and the torrent written is the
    snapshot's info dictionary (09 §9.16, `torrent.info`) with those layers —
    never one libtorrent names itself. Until 2026-12-02 the torrent was
    libtorrent's own, named after the member's last directory: a SLICED
    member's name holds a "/" ("records-family=astronomy/range=0"), which no
    torrent libtorrent builds can carry, so every sliced member's infohash
    differed and all 4,009 of wikidata's were refused, bytes matching
    (München, 2026-12-02)."""
    lt = _lt()
    file = member_dir / torrent.path
    size = file.stat().st_size
    if size != torrent.length:
        return None                    # grown or cut since: not the snapshot's file
    fs = lt.file_storage()
    fs.add_file(f"{member_dir.name}/{torrent.path}", size)
    t = lt.create_torrent(fs, mem.PIECE_LENGTH, flags=lt.create_torrent_flags_t.v2_only)
    lt.set_piece_hashes(t, str(member_dir.parent))
    made = lt.bdecode(lt.bencode(t.generate()))
    if _pieces_root(made, torrent.path) != mem.raw_digest(torrent.root):
        return None                    # a changed byte: not the snapshot's file
    data = mem.bencode({"info": torrent.info,
                        **({"piece layers": made[b"piece layers"]} if made.get(b"piece layers") else {})})
    theirs = str(lt.torrent_info(lt.bdecode(data)).info_hashes().v2)
    if theirs != torrent.infohash[7:]:
        return None                    # the snapshot's info dict is not its infohash
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{theirs}.torrent"
    out.write_bytes(data)
    return out


def _pieces_root(made: dict, path: str) -> bytes | None:
    """The pieces root libtorrent gave the file at `path` of its file tree."""
    node = (made.get(b"info") or {}).get(b"file tree") or {}
    for part in path.split("/"):
        node = node.get(part.encode("utf-8")) if isinstance(node, dict) else None
        if node is None:
            return None
    leaf = node.get(b"") if isinstance(node, dict) else None
    return leaf.get(b"pieces root") if isinstance(leaf, dict) else None


def seed_root(share_root: Path, snapshot_id: str, member: str, path: str, torrent_path: Path,
              target: Path) -> Path:
    """The `root` a seed is served from (`torrent_publish.seed`: its save path
    is the root's parent), where libtorrent will look for the file: under the
    torrent's NAME as libtorrent stores it, which for a sliced member is not
    the member's (libtorrent drops the "/" of "records-family=astronomy/range=0").
    A file libtorrent lays out at another path than `_place`'s gets a link of
    its own there, to the same SHARD file."""
    from app.share import transport
    lt = _lt()
    _index, at = transport._locate(lt.torrent_info(str(torrent_path)), member, path)
    snap = share_root / snapshot_id
    if "/" not in at:
        # a one-file tree at its root: a single-file torrent named after the
        # file, served from `<member>/<file>` (`_place`'s link)
        return snap / member / path
    link = snap / at
    if link != snap / member / path:
        link.parent.mkdir(parents=True, exist_ok=True)
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(Path(target).resolve())
    return snap / at.split("/", 1)[0]


def selection(collection) -> dict[str, Any]:
    """What the collection's file narrows serving to (07 §7.8 `share_slices`,
    `share_kinds`; 04 §4.3): None for each means everything this copy holds."""
    sl, kd = getattr(collection, "share_slices", None), getattr(collection, "share_kinds", None)
    return {"slices": sorted(sl) if sl is not None else None, "kinds": sorted(kd) if kd is not None else None}


def serves(collection, member_name: str) -> bool:
    """Whether the narrowing lets this member be served. A whole-collection
    member — terms, validation, the slicing map, calibration, seals — is always served: it is
    what any fetcher needs before a slice is of use to it."""
    from app.share import holdings
    from app.rage import origin_only
    if origin_only.refusal(collection, member_name) is not None:
        return False                     # RAGE's gate: never handed on, whatever the narrowing (04 §4.4)
    kind = holdings.kind_of(member_name)
    if kind in holdings.WHOLE_KINDS:
        return True
    want = selection(collection)
    if want["kinds"] is not None and kind not in want["kinds"]:
        return False
    sl = holdings.slice_of(member_name)
    if want["slices"] is not None and sl is not None and sl not in want["slices"]:
        return False
    return True


def publish(collection, snapshot: sn.Snapshot, shard_dir: Path, state_dir: Path, con,
            log: Callable[[str], None] | None = None, *, alignment=None) -> list[dict[str, Any]]:
    """Every member of `snapshot` whose files the SHARD holds, as the
    entries the worker's seeder serves (app/acquire/seeding.py
    `record_published`'s shape, plus the member, its path, the snapshot).
    The list REPLACES what an earlier snapshot published, and the earlier
    torrents' files go, so nothing of a past snapshot is started again.

    INCREMENTAL within a snapshot (2026-10-19): an entry published before
    for this snapshot whose torrent file and link are still in place is
    kept as it is, not hashed again — so a bundle that lands after the
    first publish costs its own four files, never the 3,170 of gutenberg.
    Until then `sync` published only on a snapshot or selection change,
    and every bundle made after that was offered and announced but never
    seeded: 331 of the node's, each a 120 s wait for whoever asked
    (p2p-review-open-issues.md §8).

    `alignment` (app/share/frozen.py) is a FROZEN collection's: a file whose
    torrent is not that file's in the newest snapshot read is not served,
    nor a bundle whose part is not (04 §4.3, amended 2026-11-07). Each file
    is its own torrent (09 §9.16), so a member partly aligned serves its
    aligned files."""
    from app.acquire import seeding
    share_root = Path(state_dir) / SHARE_DIR
    torrents_dir = share_root / TORRENTS_DIR
    entries: list[dict[str, Any]] = []
    refused: list[str] = []
    members = list(mem.members_of(snapshot, shard_dir=shard_dir))
    codex = getattr(collection, "codex", None)
    from app.share import contribute
    for space in contribute.segments_of(codex):
        # the bundles this peer holds for the space (09 §9.7, §9.16): served
        # from state/bundles/, never from the SHARD — under every admitted
        # segment, each bundle under its own (A1f). An annotations collection
        # has no space and so no bundles (02 §2.10)
        members += mem.bundle_members(Path(state_dir), space)
    # what was published before, for ANY snapshot: a file whose (member, path,
    # infohash) is the same is the same torrent, so its .torrent is kept and
    # only its link is placed under this snapshot — a twin collection's first
    # publish (A1f) re-hashes nothing (RULE 1)
    previous: dict[tuple, dict[str, Any]] = {}
    try:
        withdrawn = json.loads(db.get_control(con, WITHDRAWN_KEY) or "[]")
    except ValueError:
        withdrawn = []
    for e in [*withdrawn, *seeding.read_published(con)]:
        k = (e.get("member"), e.get("path"))
        if k not in previous or e.get("snapshot_id") == snapshot.snapshot_id:
            previous[k] = e
    kept = 0
    withheld = 0
    for member in members:
        if not serves(collection, member.name):
            continue                                     # narrowed out (`share --slices/--kinds`)
        base = Path(member.base) if member.base is not None else Path(shard_dir)
        if not all((base / f.path).is_file() for f in member.files):
            continue                                     # a slice this copy does not hold
        if alignment is not None and member.name.startswith("bundle-") \
                and not alignment.bundle_dir(member.base):
            withheld += len(member.files)                # frozen: its part changed upstream
            continue
        for t in member.torrents():
            if alignment is not None and member.listed_by_a_snapshot \
                    and not alignment.file(t.path, t.root, t.length):
                withheld += 1                            # frozen: this file changed upstream
                continue
            old = previous.get((member.name, t.path))
            if old is not None and old.get("info_hash") == t.infohash[7:] \
                    and Path(str(old.get("torrent_path"))).is_file():
                if old.get("snapshot_id") == snapshot.snapshot_id \
                        and (share_root / snapshot.snapshot_id / member.name / t.path).exists():
                    entries.append(old)                  # published before, in place: not hashed again
                    kept += 1
                    continue
                # published under another snapshot (a twin's first publish):
                # the same torrent, its link placed anew — no hash pass
                member_dir = _place(share_root, snapshot.snapshot_id, member.name, t.path, base / t.path)
                root = seed_root(share_root, snapshot.snapshot_id, member.name, t.path,
                                 Path(str(old.get("torrent_path"))), base / t.path)
                entries.append({**old, "root": str(root), "snapshot_id": snapshot.snapshot_id,
                                "collection_id": snapshot.collection_id, "member_root": member.root})
                kept += 1
                continue
            member_dir = _place(share_root, snapshot.snapshot_id, member.name, t.path,
                                base / t.path)
            torrent_path = build_torrent(member_dir, t, torrents_dir)
            if torrent_path is None:
                refused.append(f"{member.name}: {t.path}")
                continue
            # libtorrent reads a one-file tree at its root — `validation`,
            # `terms`, each file of a bundle — as a SINGLE-FILE torrent named
            # after the file, and a seed serves it from `<save path>/<file>`;
            # a nested path stays `<save path>/<member>/<path>`. The seeder
            # takes the save path as the parent of `root`, so a flat file's
            # root is the file itself and a nested one's the member directory
            # (found 2026-10-07: a fetcher got the metadata and no piece ever)
            root = seed_root(share_root, snapshot.snapshot_id, member.name, t.path, torrent_path, base / t.path)
            entries.append({
                "name": member.name, "torrent_path": str(torrent_path),
                "root": str(root), "info_hash": t.infohash[7:],
                "magnet": f"magnet:?xt=urn:btmh:1220{t.infohash[7:]}",
                "files": 1, "bytes": t.length, "member": member.name, "path": t.path,
                "member_root": member.root, "snapshot_id": snapshot.snapshot_id,
                "collection_id": snapshot.collection_id,
            })
    keep = {e["torrent_path"] for e in entries}
    for old in torrents_dir.glob("*.torrent") if torrents_dir.is_dir() else []:
        if str(old) not in keep:
            old.unlink()
    from app.share import possession
    for old in share_root.iterdir() if share_root.is_dir() else []:
        if old.is_dir() and old.name not in (TORRENTS_DIR, snapshot.snapshot_id, possession.PARTS):
            shutil.rmtree(old, ignore_errors=True)
    # the parts' record lists (possession.part_records) are keyed on the part
    # ROOT, read once per root: kept across republishes — swept with the rest,
    # every Library view decoded the whole SHARD again on the request path,
    # 170 s every few minutes while gutenberg contributed (München,
    # 2026-10-27) — and pruned to the roots this snapshot still has
    roots = {f"{str(s.root).split(':')[-1]}.json" for s in snapshot.shards}
    parts_dir = share_root / possession.PARTS
    for old in parts_dir.glob("*.json") if parts_dir.is_dir() else []:
        if old.name not in roots:
            old.unlink(missing_ok=True)
    db.set_control(con, seeding.TORRENT_PUBLISHED_KEY, json.dumps(entries))
    db.set_control(con, WITHDRAWN_KEY, "[]")         # its torrents are this publish's now, or gone
    record = {
        "snapshot_id": snapshot.snapshot_id, "snapshot_hash": snapshot.hash,
        "selection": selection(collection),
        "bundles": bundles_fingerprint(state_dir, contribute.segments_of(codex) or None),
        "torrents": len(entries), "refused": refused, "at": time.time()}
    if alignment is not None:
        # what the served set was judged against, for `sync` to see it move
        # (a newer snapshot read, the freeze lifted) and for a display
        record.update({"aligned_with": aligned_stamp(alignment), "withheld": withheld})
    db.set_control(con, CONTROL_KEY, json.dumps(record))
    if log is not None:
        log(f"[{collection.name}] share: {len(entries)} torrent(s) of snapshot "
            f"{snapshot.snapshot_id} served ({len(entries) - kept} new)"
            + (f"; {len(refused)} file(s) refused, not what the snapshot says: {refused}" if refused else "")
            + (f"; frozen: {withheld} file(s) changed upstream in snapshot {alignment.newest_id} "
               f"not served" if alignment is not None and withheld else ""))
    return entries


def aligned_stamp(alignment) -> str | None:
    """What a frozen collection's served set is judged against — `frozen:`
    and the newest snapshot read, or `frozen:own` — and None when it is not
    frozen: kept in `share_served` beside the snapshot id."""
    if alignment is None:
        return None
    return "frozen:own" if alignment.everything else f"frozen:{alignment.stamp}"


def served(con) -> dict[str, Any] | None:
    raw = db.get_control(con, CONTROL_KEY)
    if not raw:
        return None
    try:
        got = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def keys_for(codex, snapshot: sn.Snapshot, resolve) -> list[bytes]:
    """The collection key and the lineage key of a served snapshot (04 §4.2),
    under its PERIOD's id: one made within a period (`2026-11.01`, 09 §9.4,
    amended 2026-12-08) is announced where a searcher with no Codex probes
    (`fetch.probe_ids`: periods only), and the pull then answers the newest."""
    sid = sn.period_of(snapshot.snapshot_id)
    return [mem.collection_key(codex.collection_id, sid),
            mem.lineage_key(_lineage_id(codex, resolve), sid)]


def swarm_port(session, configured: int | None) -> int | None:
    """The port the swarm key is announced with: `[node] peer_port` as peers
    reach it (07 §7.8), else the session's own listening port."""
    if configured:
        return configured
    try:
        return int(session.listen_port()) or None
    except Exception:   # noqa: BLE001 — a session that names no port announces no swarm
        return None


def announce(session, keys: list[bytes], port: int, *, now: float | None = None) -> int:
    """Each key announced through the DHT, once per ANNOUNCE_EVERY_S; how
    many were announced now. A session with the DHT off announces nothing."""
    now = time.time() if now is None else now
    lt = _lt()
    n = 0
    for k in keys:
        if _last_announce.get(k, 0.0) + ANNOUNCE_EVERY_S > now:
            continue
        session.dht_announce(lt.sha1_hash(k), port, 0)
        _last_announce[k] = now
        n += 1
    return n


_last_pointer_put: dict[str, float] = {}


def publish_pointer(collection, session, *, now: float | None = None, key=None, own_key: str | None = None,
                    log: Callable[[str], None] | None = None) -> bool:
    """03 §3.7, 09 §9.11: a certified collection whose certifier is THIS
    peer has the pointer `hold collection certify` wrote put into the DHT
    under its key, once per ANNOUNCE_EVERY_S — a mutable item lives about
    as long as an announcement. Whether a put was made."""
    from app.hold import certify
    from app.share import pointer as pointer_mod
    codex = getattr(collection, "codex", None)
    if session is None or codex is None or codex.publication != "certified" or codex.certifier is None:
        return False
    now = time.time() if now is None else now
    if _last_pointer_put.get(codex.collection_id, 0.0) + ANNOUNCE_EVERY_S > now:
        return False
    if own_key is None:
        try:
            from app.store import identity
            own_key = identity.own()
        except Exception:   # noqa: BLE001 — no key: not the certifier
            return False
    if own_key != codex.certifier.key:
        return False
    from app.engines import collections as collections_mod
    root = collections_mod.louise_root() / "collections"
    doc = certify.read_pointer(root, collection.name, codex)
    if doc is None:
        return False
    if key is None:
        from app.bundles import keys as node_keys
        key = node_keys.load_signing_key()
    # the attempt is what waits the interval, not the success: a put that
    # failed was retried and logged every beat, every 10 s (2026-10-07)
    _last_pointer_put[codex.collection_id] = now
    pointer_mod.put(session, codex, doc, key)
    if log:
        log(f"[{collection.name}] share: pointer seq {doc['body']['seq']} → snapshot "
            f"{doc['body']['snapshot_id']} put into the DHT under the certifier's key (09 §9.11)")
    return True


def unpublish(collection, state_dir: Path, con, log=None, *, graceful: bool = False) -> int:
    """Nothing of this collection served: its torrents dropped from the
    seeder, its entries and tree removed. How many torrents were dropped.

    `graceful` (sharing switched off, operator 2026-11-01: "complete the
    transfers ongoing, do not cut the data transfer abruptly"): nothing new
    is served or announced from now on, and the torrents finish what their
    peers asked for (`seeding.Seeder.drain`). The tree they read stays until
    the last of them is gone (`settle_stopped`)."""
    from app.acquire import seeding
    entries = seeding.read_published(con)
    mine = [e for e in entries if e.get("member")]
    hashes = [e["info_hash"] for e in mine]
    seeder_ = seeding.get_seeder()
    n = seeder_.drain(hashes) if graceful else seeder_.drop(hashes)
    db.set_control(con, seeding.TORRENT_PUBLISHED_KEY,
                   json.dumps([e for e in entries if not e.get("member")]))
    # what was served is remembered with its .torrent files (`remove_served`
    # keeps them): a copy back in use — a quarantine an engine swap opened
    # (03 §3.6) — is served again without hashing its snapshot again (RULE 1)
    db.set_control(con, WITHDRAWN_KEY, json.dumps(mine))
    db.set_control(con, CONTROL_KEY, json.dumps({"snapshot_id": None, "torrents": 0,
                                                 "stopping": n if graceful else 0,
                                                 "at": time.time()}))
    if not graceful:
        remove_served(state_dir)
    if log is not None and mine:
        log(f"[{collection.name}] share: stopped; " + (
            f"{n} torrent(s) finish the transfers under way, nothing new is served" if graceful
            else f"{n} torrent(s) dropped"))
    return n


def remove_served(state_dir: Path) -> None:
    """The served tree goes; the parts' uid lists (`possession.PARTS`) and
    the .torrent files (`TORRENTS_DIR`, named by `WITHDRAWN_KEY`) stay, as
    `publish` keeps them across republishes. A .torrent is reused only where
    its infohash, made from the file's root, is the one asked. Each list is keyed by its
    part's content root, so it is derived data valid forever and not part of
    what is served (München, 2026-12-09: wikidata's stop at 09:54Z took all
    4,009 lists with it, and the publisher and the stats-publisher then
    streamed every record of every part back, the card at 5.6 % for 40 min)."""
    share = Path(state_dir) / SHARE_DIR
    if not share.is_dir():
        return
    from app.share import possession
    for child in share.iterdir():
        if child.name in (possession.PARTS, TORRENTS_DIR):
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def settle_stopped(collection, state_dir: Path, con, log=None) -> bool:
    """A graceful stop whose transfers are all over: the served tree
    removed and the stop recorded as done. True when it settled."""
    from app.acquire import seeding
    now_served = served(con) or {}
    if not now_served.get("stopping") or seeding.get_seeder().draining(collection.name):
        return False
    remove_served(state_dir)
    db.set_control(con, CONTROL_KEY, json.dumps({**now_served, "stopping": 0, "at": time.time()}))
    if log is not None:
        log(f"[{collection.name}] share: stopped; the transfers under way have finished")
    return True


def wants_serving(collection) -> bool:
    """`share = true` in its file, a public Codex whose space is half
    precision or better (app/share/precision.py; operator, 2026-12-06), and
    in use on this peer (03 §3.6; 04 §4.3)."""
    from app.hold import copy_state
    from app.share import precision
    codex = getattr(collection, "codex", None)
    if codex is None or not precision.shares(collection):
        return False
    if getattr(codex, "privacy", "public") != "public":
        return False
    return copy_state.of(collection).in_use


def refusal(collection, member_name: str | None = None) -> str | None:
    """Why this peer does not give `collection` — or, with `member_name`,
    that member of it — to another peer; None when it does. THE resolution
    the paths that hand a collection's content out ask: the digest (what is
    announced, app/share/gossip.py) and every pull answer (its Codex, a
    snapshot, the attestations, a part patch: app/share/messages.py
    `withheld`), beside the worker's live seeding set
    (app/acquire/seeding.py), so what is announced, seeded and answered
    cannot differ (04 §4.2: "announcing what you do not serve would be a
    lie"). In order: the share itself (`wants_serving`: share = true, half
    precision or better, public, in use); this peer's acknowledgement of a
    yellow or red collection's terms (04 §4.4: "a sharer without one does
    not announce or serve the gated members"; invariant 9, resolved by
    app/engines/licensing.py and nowhere else); the narrowing of `share
    --slices/--kinds` for a member (`serves`). Found 2026-12-11: a pull for
    a part patch was answered with a red collection's record lines whatever
    the sharer's acknowledgement, `share` flag or narrowing, and the digest
    named an unacknowledged collection's members the seeder withheld."""
    from app.engines import licensing
    if not wants_serving(collection):
        return "not shared from this peer (share, precision, privacy or copy not in use)"
    try:
        missing = licensing.state_for(collection) == licensing.MISSING
    except Exception:   # noqa: BLE001 — a gate error withholds, never serves
        missing = True
    if missing:
        return "its terms are not acknowledged on this peer (04 §4.4)"
    if member_name is not None:
        from app.rage import origin_only
        why = origin_only.refusal(collection, member_name)   # RAGE's gate (04 §4.4)
        if why is not None:
            return why
    if member_name is not None and not serves(collection, member_name):
        return f"{member_name} is narrowed out by share --slices/--kinds (04 §4.3)"
    return None


#: (thread, manifest path) -> the connection this thread keeps for an
#: annotations collection. The worker's seeding thread opens a connection
#: per collection of `load_all()` and passes them in; an annotations
#: collection is not in that list (02 §2.10: nothing for the worker to run),
#: so its connection is kept here — by PATH, never by name (CLAUDE.md), and
#: per thread, since SQLite connections are thread-affine.
_annotation_cons: dict[tuple[int, str], Any] = {}


def with_annotations(collections, cons: dict) -> tuple[list, dict]:
    """The worker's collections plus the annotations collections and the
    OFFLINE collections this node holds, and a connection map covering them
    all: what is shared is every collection the node holds — an annotations
    collection like any (02 §2.10), and an offline one, which nobody
    searches and nothing processes, still seeds (07 §7.8 `state`; operator,
    2026-11-29, Q3: peers keep a source and do not see it go dormant, 08
    §8.6). A LOCKED one is not shared (operator, 2026-11-27). The worker's
    own map is not changed."""
    import threading
    from app.engines import collections as collections_mod
    from app.store import db
    names = {c.name for c in collections}
    try:
        extra = [a for a in collections_mod.load_annotations() if a.name not in names]
    except Exception:   # noqa: BLE001 — a listing that fails shares what it can
        extra = []
    try:
        listed = names | {a.name for a in extra}
        extra += [c for c in collections_mod.load_offline()
                  if c.name not in listed and not getattr(c, "locked", False)]
    except Exception:   # noqa: BLE001, S110 — a listing that fails shares what it can
        pass
    tid = threading.get_ident()
    live, merged = set(), dict(cons)
    from app.hold import shelf_mover
    for a in extra:
        k = (tid, str(a.manifest_path))
        # ITS FOLDER MOVES (app/hold/shelf_mover.py, operator 2026-12-07 "C"):
        # listed — its torrents go on, reading — but WITHOUT a manifest
        # connection, the one this thread held closed below, so nothing holds
        # the manifest while it is copied and switched. The look and the
        # connect are one step against the mover's mark (`still`): a mark
        # after the look finds the connection, and waits for it to close
        with shelf_mover.still(a.name) as still:
            if not still:
                continue
            live.add(k)
            if k in _annotation_cons and db.stale(_annotation_cons[k], a):
                # forgotten and made again at the path, or its manifest
                # replaced: the handle kept is to the file that left
                try:
                    _annotation_cons.pop(k).close()
                except Exception:   # noqa: BLE001 — one handle, not the beat
                    _annotation_cons.pop(k, None)
            if k not in _annotation_cons:
                try:
                    _annotation_cons[k] = db.connect(a)
                except Exception:   # noqa: BLE001 — one manifest, not the beat
                    continue
        merged[a.name] = _annotation_cons[k]
    for k in [k for k in _annotation_cons if k[0] == tid and k not in live]:
        try:
            _annotation_cons.pop(k).close()
        except Exception:   # noqa: BLE001
            _annotation_cons.pop(k, None)
    return list(collections) + extra, merged


def holds(manifest_path) -> bool:
    """Does a seeder's thread hold a connection on `manifest_path` now
    (`with_annotations`)? What the shelf mover waits on before a byte of
    an offline collection's folder moves (app/hold/shelf_mover.py)."""
    want = os.path.normpath(str(manifest_path))
    return any(os.path.normpath(k[1]) == want for k in list(_annotation_cons))


#: the collections whose served tree waits for another writer, said once each
_deferred: set[str] = set()


@contextlib.contextmanager
def _door(root: Path, name: str, log: Callable[[str], None] | None):
    """THE SEEDER WRITES A COLLECTION'S FOLDER — its served tree under
    `state/share/`, its .torrent files, the served record in its manifest —
    from the stats publisher's thread, for EVERY collection the node holds:
    the ones it runs, the paused, the offline, the annotations. It asked
    nobody (2026-12-19): a publish ran beside a `hold` command holding the
    collection (07 §7.7: one writer), and its `mkdir(parents=True)` made
    `<root>/<name>/state/share/` again behind a forget. Through
    `at_work.may_write`: under the node's lock where the node runs the
    collection (registered, so a retirement waits for it), else under the
    write lock taken for the time of the write; where another writer holds
    it or its folder is gone, not now — said once, asked again next beat."""
    from app.store import at_work
    with at_work.may_write(root, name, "its served tree (the seeder)") as mine:
        if mine:
            _deferred.discard(name)
        elif name not in _deferred:
            _deferred.add(name)
            if log is not None:
                log(f"[{name}] share: its served tree is not written now — another writer holds the "
                    f"collection, or its folder is gone; asked again each beat")
        yield mine


def sync(collections, cons: dict, control_con, worker_state: str, *,
         session=None, port: int | None = None, peer_port: int | None = None,
         now: float | None = None, log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """One beat of the worker's seeding thread, before app/acquire/seeding
    ticks: publish the current snapshot of every collection this peer gives
    (`refusal` is None) and is not yet published at that snapshot; unpublish
    one it gives no longer; announce the served keys when the mode seeds — the
    collection and lineage keys with `port`, where the peer messages
    answer, and the swarm key with the swarm's (04 §4.2): three per
    snapshot, however many members it has. The annotations collections
    held are among them (`with_annotations`)."""
    from app.engines import collections as collections_mod
    from app.store import node_state
    from app.hold import collection as col
    collections, cons = with_annotations(collections, cons)
    root = collections_mod.louise_root() / "collections"
    out: dict[str, Any] = {"published": [], "unpublished": [], "announced": 0, "swarm": 0,
                           "pointers": 0}
    seeds = node_state.runs(worker_state, node_state.SEED)
    from app.share import frozen as frozen_mod
    frozen = frozen_mod.frozen_names()
    for c in collections:
        con = cons.get(c.name)
        if con is None:
            continue
        state_dir = root / c.name / "state"
        # `refusal`, not `wants_serving` alone (2026-12-18): a collection
        # shared in its file whose terms this peer has not acknowledged was
        # published here and its keys announced through the DHT, while the
        # digest named nothing of it, the live set withheld its torrents
        # (app/acquire/seeding.py) and a pull answered nothing — a searcher
        # led to a peer that gives it nothing (04 §4.2: "announcing what you
        # do not serve would be a lie"; §4.4)
        try:
            given = refusal(c) is None
        except Exception:   # noqa: BLE001 — a gate that fails withholds, never serves
            given = False
        if not given:
            was = served(con) or {}
            if was.get("snapshot_id") or was.get("stopping"):
                # WRITTEN THROUGH THE DOOR (`_door`): asked only where there
                # is something to write, so a collection not shared costs
                # one read a beat, as before
                with _door(root, c.name, log) as mine:
                    if mine and was.get("snapshot_id"):
                        # sharing switched off, the copy left use, or its terms are no
                        # longer acknowledged here: the transfers under way finish,
                        # nothing new starts (operator, 2026-11-01)
                        unpublish(c, state_dir, con, log, graceful=True)
                        out["unpublished"].append(c.name)
                    elif mine:
                        settle_stopped(c, state_dir, con, log)
            continue
        shard_dir = col.shard_dir_of(root, c.name)
        snap = current_snapshot(shard_dir)
        if snap is None:
            continue
        now_served = served(con)
        from app.share import contribute
        space = contribute.segments_of(c.codex) or None
        held_bundles = None
        if space is not None and now_served is not None:
            # a bundle landed since the last publish — made here or taken in
            # — is offered and announced, so it must be served: the held set
            # is listed at most once a BUNDLE_SCAN_S (a listing, no hashing)
            t = time.time() if now is None else now
            if t - _last_bundle_scan.get(c.name, 0.0) >= BUNDLE_SCAN_S:
                _last_bundle_scan[c.name] = t
                held_bundles = bundles_fingerprint(state_dir, space)
        # A FROZEN COLLECTION serves what is aligned (04 §4.3, amended
        # 2026-11-07): served again when what it is judged against moves — a
        # newer snapshot read aside, the freeze set or lifted. One stat of the
        # aside directory a beat; the alignment is loaded only on a change
        is_frozen = c.name in frozen
        ref = frozen_mod.reference_stamp(root, c.name) if is_frozen else None
        was_frozen = (now_served or {}).get("aligned_with") is not None
        moved = was_frozen != is_frozen or (is_frozen and (now_served or {}).get("aligned_ref") != ref)
        if now_served is None or now_served.get("snapshot_id") != snap.snapshot_id \
                or now_served.get("selection", selection(c)) != selection(c) \
                or (held_bundles is not None and now_served.get("bundles") != held_bundles) or moved:
            # a narrowing or the held bundles changed while the snapshot did not: served again
            with _door(root, c.name, log) as mine:
                if mine:
                    aligned = frozen_mod.alignment_for(root, c, snap, frozen=frozen) if is_frozen else None
                    publish(c, snap, shard_dir, state_dir, con, log, alignment=aligned)
                    if is_frozen:
                        db.set_control(con, CONTROL_KEY,
                                       json.dumps({**(served(con) or {}), "aligned_ref": ref}))
                    out["published"].append(c.name)
            if not mine:
                # not published now: what is served is not this snapshot, and
                # announcing its keys would be announcing what is not served
                # (04 §4.2). The next beat asks again
                continue
        if is_frozen and not (served(con) or {}).get("torrents"):
            continue                       # frozen with nothing aligned: nothing to announce (04 §4.2)
        if seeds and session is not None and port:
            keys = keys_for(c.codex, snap, col.resolver(root))
            out["announced"] += announce(session, keys, port, now=now)
            sport = swarm_port(session, peer_port)
            if sport:
                out["swarm"] += announce(session, [mem.swarm_key(c.codex.collection_id, snap.snapshot_id)],
                                         sport, now=now)
            try:
                out["pointers"] += int(publish_pointer(c, session, now=now, log=log))
            except Exception as e:   # noqa: BLE001 — a put that fails never stops the beat
                if log:
                    log(f"[{c.name}] share: pointer not put: {type(e).__name__}: {e}"[:300])
    return out
