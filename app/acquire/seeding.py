"""Worker-managed torrent seeding, with UPLOAD ACCOUNTING.

The node's peer plane gives bytes back as well as taking them — but until
this module existed nothing did the giving on the worker's own: `torrent
publish` wrote a .torrent, `seed()` existed as a CLI convenience, and no
seeder ever reported a byte into the transfer manager's UP bucket
(observed on the Network page: a "seeding / up" column that could only
ever read 0 — an invariant-5 violation in waiting, the same class as the
rsync download accounting once was).

Now:
- `torrent publish` records the published torrent per collection (control
  key TORRENT_PUBLISHED_KEY — a catalogue entry: what to seed and from
  where). Desired state? No: an observation of what this node built; the
  .torrent file itself is the artifact. Deleting the file stops seeding.
- The worker's telemetry thread calls `tick()` every few seconds: it
  starts seeding every published torrent whose file exists, pauses/resumes
  them with the worker state (seeding runs under run everything,
  download/seeding only and seeding only; pause stops it), and ACCOUNTS
  the bytes uploaded since the last tick into the UP bucket under
  Priority.SEEDING — libtorrent's per-torrent total_upload is the
  authoritative counter, sampled as deltas.
- It keeps the seeding table (ROWS_TABLE on the control collection, a row
  a torrent) for the Network page: torrent, size, peers, uploaded — written
  only while a page asks for it (`ask`, `wanted`), and then only the rows
  that changed (operator, 2026-12-11: "just update the changes, and update
  it only when a page asks for it", after the beat rewrote a 25 MB value
  every 10 s). What changed comes from libtorrent itself:
  `post_torrent_updates`, whose `state_update_alert` carries only the
  torrents whose status changed (`Seeder.statuses`).

Everything here is best-effort telemetry around a libtorrent session; a
failure logs and never stops the worker.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from ..store import db, node_state
from ..transfer.bucket import Priority
from ..transfer.manager import Direction, get_manager

TORRENT_PUBLISHED_KEY = "torrent_published"    # per collection
#: the table's old form: one JSON value on the control collection, rewritten
#: whole every beat (25,101,285 bytes for 56,289 torrents, München
#: 2026-12-11). Deleted by the first publish of ROWS_TABLE
SEEDING_TABLE_KEY = "seeding_table"
#: when a page last asked for the table (`ask`), and when the beat last
#: brought it up to date (`Seeder.publish_rows`) — control keys
SEEDING_ASKED_KEY = "seeding_table_asked"
SEEDING_AT_KEY = "seeding_table_at"
#: the table: a row a torrent, written where a row changed
ROWS_TABLE = "seeding_rows"
#: a page asks at most this often (app/surfaces/web.py)...
ASK_EVERY_S = 10.0
#: ...and the beat keeps the table current while one asked within this long
ASK_FRESH_S = 30.0
#: the longest a beat waits for libtorrent's answer to `post_torrent_updates`
#: (measured 6 ms on 50 torrents, libtorrent 2.1.1.0)
STATE_WAIT_S = 0.5
#: handles asked their status directly each beat, in turn, whatever the
#: feed said: a change libtorrent does not report (a peer that connects
#: and moves nothing) or an alert lost to a full queue is seen within
#: len/SWEEP beats, at ~36 µs a handle
SWEEP = 256
#: the modes that seed — read off the one table of what a mode runs
#: (app/store/node_state.py: MODE_RUNS), never a second list: "pause" seeds nothing
SEEDING_STATES = tuple(state for state in db.WORKER_STATES
                       if node_state.runs(state, node_state.SEED))


def record_published(con, entry: dict) -> None:
    """Called by `torrent publish`: what this collection's seeder should
    serve. `entry` is PublishedTorrent.as_catalog_entry() plus
    torrent_path and root (the directory that was hashed).

    SEVERAL torrents per collection (STATUS 5h — one per language of the
    pre-embedded corpus): the record is a list keyed on info_hash; a
    re-publish of the same torrent replaces its entry, a new one joins."""
    entries = [e for e in read_published(con)
               if e.get("info_hash") != entry.get("info_hash")
               and e.get("torrent_path") != entry.get("torrent_path")]
    entries.append(entry)
    db.set_control(con, TORRENT_PUBLISHED_KEY, json.dumps(entries))


#: the published list's text -> its entries, per process, for the beat
#: (`tick`): decoded again only when the text changes (München's py-spy,
#: 2026-12-09: the stats publisher 8.2 % of the worker's GIL, decoding each
#: collection's whole list every 10 s). Keyed on the text itself: equal text,
#: equal entries — a content key (CLAUDE.md), compared in C
_published: dict[int, tuple[str, list[dict]]] = {}


def read_published(con) -> list[dict]:
    """Every torrent this collection has published (older records held a
    single dict — read as a one-entry list). The same list object is given
    back while the stored text is unchanged: callers read it, never change it."""
    raw = db.get_control(con, TORRENT_PUBLISHED_KEY)
    if not raw:
        return []
    hit = _published.get(id(con))
    if hit is not None and hit[0] == raw:
        return hit[1]
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        return []
    entries = value if isinstance(value, list) else [value]
    got = [e for e in entries if isinstance(e, dict) and e.get("torrent_path")]
    _published[id(con)] = (raw, got)
    return got


#: the longest a graceful stop (`Seeder.drain`) waits for its peers'
#: pending requests before the torrent goes all the same
DRAIN_MAX_S = 600.0


class _Seen:
    """What the beat keeps of a handle's status: the four fields a row and
    the UP bucket read. A libtorrent `torrent_status` is ~1 KB; 56,289 of
    them kept between beats would be tens of MB of the worker's memory."""
    __slots__ = ("total_upload", "num_peers", "is_seeding", "state")

    def __init__(self, st) -> None:
        self.total_upload = int(st.total_upload)
        self.num_peers = int(st.num_peers)
        self.is_seeding = bool(st.is_seeding)
        state = getattr(st, "state", None)
        self.state = None if state is None else int(state)


def _files(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return len(value) if isinstance(value, list) else None


class Seeder:
    """One per worker process. Thread-safe; libtorrent handles are."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._handles: dict[str, object] = {}       # info_hash -> handle
        self._meta: dict[str, dict] = {}            # info_hash -> entry
        self._uploaded: dict[str, int] = {}         # info_hash -> last total_upload seen
        self._paused = False
        self._upload_limit: int | None = None       # what the session was last told
        # info_hash -> (handle, when the graceful stop began): `drain`
        self._draining: dict[str, tuple[object, float]] = {}
        # ---- what the beat keeps so that its cost follows what CHANGED
        # (München's py-spy, 2026-12-11: the stats publisher 17.6 % of the
        # worker's GIL — a status() a handle, a 25 MB table, every 10 s)
        self._entry: dict[str, dict] = {}           # key -> the published entry its meta came from
        self._by_collection: dict[str, set[str]] = {}
        self._key_of: dict[object, str] = {}        # handle -> key: the status feed's answers
        self._status: dict[str, _Seen] = {}         # key -> its last status
        self._fresh: set[str] = set()               # the keys the last `statuses` refreshed
        self._unreported: set[str] = set()          # started, not yet answered
        self._sweep: list[str] = []                 # asked directly, SWEEP a beat
        #: bumped whenever a handle leaves `_handles`: a collection whose
        #: published list was ensured whole at this generation is skipped
        self.generation = 0
        self._settled: dict[str, tuple[list, int]] = {}
        # ---- the rows table (`publish_rows`)
        self._rows_db: str | None = None            # the database the rows below are in
        self._written: dict[str, tuple[str, str]] = {}
        self._dirty: set[str] = set()
        self._all_dirty = False
        self._fixed: dict[str, tuple[dict, str]] = {}

    def limit_upload(self, session) -> int:
        """The session's upload ceiling set to the UP budget's (invariant 5):
        libtorrent meters every byte it uploads against it — the seeds' and
        a fetch's handles' alike — and 0 is unlimited. `account` only counts
        what went out after the fact, and nothing ever slowed it: an
        `up_max` in platform.toml capped no seed (2026-10-19). Told only
        when the ceiling moves. Returns the limit in force."""
        from ..transfer.manager import get_manager
        manager = get_manager()
        manager.maybe_refresh()
        rate = manager.bucket(Direction.UP).core.rate
        limit = 0 if rate is None else max(1, int(rate))
        if limit != self._upload_limit:
            session.apply_settings({"upload_rate_limit": limit})
            self._upload_limit = limit
        return limit

    # ---------------- lifecycle ----------------

    def _track(self, key: str, handle, entry: dict, collection_name: str) -> None:
        """Under the lock: `key` served by `handle` from `entry`."""
        old = self._meta.get(key, {}).get("collection")
        if old is not None and old != collection_name:
            self._by_collection.get(old, set()).discard(key)
        self._meta[key] = {**entry, "collection": collection_name}
        self._entry[key] = entry
        self._by_collection.setdefault(collection_name, set()).add(key)
        self._key_of[handle] = key
        self._dirty.add(key)

    def _forget(self, key: str, handle) -> None:
        """Under the lock: every trace of `key` but `_handles`/`_draining`,
        which the caller pops."""
        meta = self._meta.pop(key, None) or {}
        self._by_collection.get(meta.get("collection"), set()).discard(key)
        self._entry.pop(key, None)
        self._uploaded.pop(key, None)
        self._status.pop(key, None)
        self._unreported.discard(key)
        self._fixed.pop(key, None)
        if handle is not None and self._key_of.get(handle) == key:
            self._key_of.pop(handle, None)
        self._dirty.add(key)                        # its row goes
        self.generation += 1

    def ensure(self, collection, entry: dict) -> bool:
        """Seed `entry` if not already; False when the .torrent is gone
        (the operator deleted it — that IS how seeding is stopped)."""
        # the key before any Path: a handle already started is answered by
        # a dict, never by building a Path and stat-ing it (2026-12-09)
        key = entry.get("info_hash") or str(Path(entry["torrent_path"]))
        with self._lock:
            if key in self._handles:
                if self._entry.get(key) is not entry:
                    # the published list was decoded again (its text changed):
                    # the row follows its entry
                    if self._entry.get(key) != entry or key not in self._meta:
                        self._track(key, self._handles[key], entry, collection.name)
                    else:
                        self._entry[key] = entry
                return True
        torrent_path = Path(entry["torrent_path"])
        if not torrent_path.is_file():
            return False
        with self._lock:
            if key in self._handles:
                return True
            stopping = self._draining.pop(key, None)
            if stopping is not None:
                # shared again while its graceful stop ran: the same handle
                # resumes (libtorrent refuses the torrent added twice)
                self._handles[key] = stopping[0]
                self._track(key, stopping[0], entry, collection.name)
        if stopping is not None:
            try:
                if not self._paused:
                    stopping[0].resume()
            except Exception:   # noqa: BLE001 — a dead handle is re-added next beat
                with self._lock:
                    self._handles.pop(key, None)
                    self._forget(key, stopping[0])
            return True
        from .torrent_publish import seed
        root = Path(entry.get("root") or collection.corpus_dir)
        # a SHARD member (app/share/seeder.py's entries name one) is found
        # under its snapshot's keys and dialled by address, never announced
        # by its own infohash: the DHT costs per collection, not per part
        handle = seed(torrent_path, root, announce="member" not in entry)
        with self._lock:
            self._handles[key] = handle
            self._track(key, handle, entry, collection.name)
            self._uploaded.setdefault(key, 0)
            self._unreported.add(key)
            if self._paused:
                handle.pause()
        return True

    def settled(self, name: str, entries: list) -> bool:
        """`entries` (the very list `read_published` gave) was ensured whole
        for `name` and no handle has left since: nothing in it can need
        starting. The beat skips it — 56,289 `ensure` calls every 10 s
        answered nothing (München's py-spy, 2026-12-11)."""
        hit = self._settled.get(name)
        return hit is not None and hit[0] is entries and hit[1] == self.generation

    def settle(self, name: str, entries: list, generation: int) -> None:
        """Every entry of `entries` is served, as of `generation` (read
        before the first `ensure` of the pass)."""
        self._settled[name] = (entries, generation)

    def retain(self, live_names: set) -> list[str]:
        """Stop seeding anything belonging to a collection this node no
        longer holds. Returns the names dropped.

        REMOVING, not pausing. `set_paused` is a single node-wide flag that
        resumes every handle the moment the worker state allows it, so a
        paused-but-retained handle silently starts uploading again. And
        deleting the `.torrent` is not a stop either: `ensure` consults the
        file only for handles it has not started, so a handle already in
        `_handles` keeps announcing regardless.

        Without this, retiring a collection stopped its INGESTION while the
        node went on announcing it on the DHT and serving its bytes for the
        life of the process — including, for a yellow-class source, after
        the acknowledgement that permitted it had gone with its file
        (invariant 9: not discovered, not imported, NOT EXCHANGED).
        """
        with self._lock:
            # by collection, not by torrent: a pass a collection, not one
            # over every torrent served, every beat
            doomed = [k for name, keys in self._by_collection.items()
                      if name not in live_names for k in keys]
            handles = []
            for k in doomed:
                h = self._handles.get(k)
                if h is None and k in self._draining:
                    h = self._draining[k][0]
                handles.append((k, h))
            for k, h in handles:
                self._handles.pop(k, None)
                self._draining.pop(k, None)
                self._forget(k, h)
            for name in [n for n, keys in self._by_collection.items() if not keys]:
                del self._by_collection[name]
        dropped = []
        for key, handle in handles:
            if handle is None:
                continue
            try:
                from .transport_torrent import get_session
                get_session().remove_torrent(handle)
            except Exception:   # noqa: BLE001 — a dead handle must not stop the others
                pass
            dropped.append(key)
        return dropped

    def drop(self, info_hashes) -> int:
        """Stop serving these torrents, whatever their collection — `share
        <collection> --stop` and a snapshot superseded (app/share/seeder.py).
        Removing, for the reason `retain` gives. How many were dropped."""
        from .transport_torrent import get_session
        n = 0
        with self._lock:
            for key in list(info_hashes):
                handle = self._handles.pop(key, None)
                if handle is None:
                    continue
                self._forget(key, handle)
                try:
                    get_session().remove_torrent(handle)
                except Exception:   # noqa: BLE001 — a dead handle is dropped all the same
                    pass
                n += 1
        return n

    def drain(self, info_hashes, *, now: float | None = None) -> int:
        """STOP SERVING GRACEFULLY (operator, 2026-11-01: "when unchecked the
        sharing of that collection shall be halted (complete the transfers
        ongoing, do not cut the data transfer abruptly)"). libtorrent's own
        graceful pause (`torrent_handle.graceful_pause`): no new peer is
        accepted, every piece request already made is answered, and only then
        are the peers disconnected. The torrent is removed once no peer is
        left (`finish_draining`, every beat), and at most DRAIN_MAX_S after
        the stop began — a peer that never lets go does not hold it open
        (invariant 2: bounded in time). How many began their stop."""
        t = time.time() if now is None else now
        started = []
        with self._lock:
            for key in list(info_hashes):
                handle = self._handles.pop(key, None)
                if handle is None:
                    continue
                self._draining[key] = (handle, t)
                self._dirty.add(key)                # its row says "stopping"
                self.generation += 1
                started.append(handle)
        try:
            import libtorrent as lt
            flag = lt.torrent_handle.graceful_pause
        except Exception:   # noqa: BLE001 — no libtorrent: nothing is serving anyway
            flag = None
        for handle in started:
            try:
                handle.pause(flag) if flag is not None else handle.pause()
            except Exception:   # noqa: BLE001 — a dead handle ends at the next beat
                continue
        return len(started)

    def finish_draining(self, *, now: float | None = None) -> list[str]:
        """The graceful stops that are over — no peer left, or DRAIN_MAX_S
        passed — removed from the session. The keys removed."""
        from .transport_torrent import get_session
        t = time.time() if now is None else now
        with self._lock:
            items = list(self._draining.items())
        done = []
        for key, (handle, since) in items:
            try:
                peers = int(handle.status().num_peers)
            except Exception:   # noqa: BLE001 — a dead handle has no peer
                peers = 0
            if peers and t - since < DRAIN_MAX_S:
                continue
            with self._lock:
                if self._draining.pop(key, None) is None:
                    continue                     # resumed meanwhile
                self._forget(key, handle)
            try:
                get_session().remove_torrent(handle)
            except Exception:   # noqa: BLE001
                pass
            done.append(key)
        return done

    def draining(self, collection_name: str | None = None) -> int:
        """Graceful stops under way, for one collection or all."""
        with self._lock:
            return sum(1 for k in self._draining
                       if collection_name is None or self._meta.get(k, {}).get("collection") == collection_name)

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            if paused == self._paused:
                return
            self._paused = paused
            self._all_dirty = True                  # every row's state moves
            handles = list(self._handles.values())
        for h in handles:
            try:
                (h.pause if paused else h.resume)()
            except Exception:   # noqa: BLE001 — a dead handle must not stop the others
                continue

    # ---------------- accounting ----------------

    def _handle(self, key: str):
        handle = self._handles.get(key)
        if handle is None:
            stopping = self._draining.get(key)
            handle = stopping[0] if stopping is not None else None
        return handle

    def _state_updates(self, session) -> list:
        """libtorrent's answer to `post_torrent_updates`: the statuses of the
        torrents whose status changed since it was last asked (its
        `state_update_alert`, handed over by whoever popped it —
        app/acquire/torrent_landed.py `note_alerts`). Waits at most
        STATE_WAIT_S; an answer later than that is taken by the next beat."""
        from . import torrent_landed, transport_torrent as tt
        seen = torrent_landed.state_update_count()
        session.post_torrent_updates(0)          # 0: no optional field queried
        deadline = time.monotonic() + STATE_WAIT_S
        while torrent_landed.state_update_count() == seen and time.monotonic() < deadline:
            tt.drain_alerts(session)             # not while a reader waits: it pops for us
            if torrent_landed.state_update_count() == seen:
                time.sleep(0.005)
        return torrent_landed.take_state_updates()

    def statuses(self) -> dict:
        """key -> its status, every handle (live and draining), for `account`
        and the rows to share. Asked of libtorrent ONCE a beat for what
        CHANGED — `session.post_torrent_updates`, whose alert carries only
        the torrents whose status moved (the standard libtorrent names for
        this) — not a `status()` call a handle: 56,289 of those every 10 s
        were the stats publisher's largest frame (München's py-spy,
        2026-12-11). Asked directly, a handle at a time: a handle started
        and not yet in the feed, and SWEEP more in turn. Without a real
        session (a test's handles), every handle directly. A handle that
        cannot answer is absent."""
        from . import transport_torrent as tt
        session = tt._session
        reported = []
        if session is not None and hasattr(session, "post_torrent_updates"):
            try:
                reported = self._state_updates(session)
                feed = True
            except Exception:   # noqa: BLE001 — a session that cannot say: every handle directly
                feed = False
        else:
            feed = False
        fresh: set[str] = set()
        with self._lock:
            for st in reported:
                try:
                    key = self._key_of.get(st.handle)
                except Exception:   # noqa: BLE001 — an unhashable handle (a binding of another shape)
                    key = None
                if key is None or (key not in self._handles and key not in self._draining):
                    continue
                try:
                    self._status[key] = _Seen(st)
                except Exception:   # noqa: BLE001
                    continue
                fresh.add(key)
            if feed:
                if not self._sweep:
                    self._sweep = list(self._handles) + list(self._draining)
                cut = max(0, len(self._sweep) - SWEEP)
                ask = [k for k in self._unreported if k not in fresh] + self._sweep[cut:]
                del self._sweep[cut:]
            else:
                ask = list(self._handles) + list(self._draining)
        for key in ask:
            handle = self._handle(key)
            if handle is None:
                continue
            try:
                seen = _Seen(handle.status())
            except Exception:   # noqa: BLE001 — its row says "no status"
                with self._lock:
                    if self._status.pop(key, None) is not None:
                        fresh.add(key)
                continue
            with self._lock:
                if key in self._handles or key in self._draining:
                    self._status[key] = seen
                    fresh.add(key)
        with self._lock:
            self._unreported -= fresh
            self._dirty |= fresh
            self._fresh = fresh
        return self._status

    def account(self, statuses: dict | None = None) -> int:
        """Bytes uploaded since the last call, credited to the UP bucket
        under SEEDING. Returns the delta (tests read it). Of the statuses
        `statuses` refreshed only, when given its own answer: a total that
        did not move has nothing to credit."""
        statuses = self.statuses() if statuses is None else statuses
        keys = list(self._fresh) if statuses is self._status else list(statuses)
        total_delta = 0
        for key in keys:
            st = statuses.get(key)
            if st is None:
                continue
            try:
                now_total = int(st.total_upload)
            except Exception:   # noqa: BLE001
                continue
            with self._lock:
                delta = max(0, now_total - self._uploaded.get(key, 0))
                self._uploaded[key] = now_total
            if delta:
                get_manager().bucket(Direction.UP).note_granted(delta, Priority.SEEDING)
                total_delta += delta
        return total_delta

    def table(self, statuses: dict | None = None) -> list[dict]:
        """Every torrent's row, as `read_table` gives it back."""
        with self._lock:
            keys = list(self._handles) + list(self._draining)
        out = []
        for key in keys:
            st = None
            if statuses is not None:
                st = statuses.get(key)
            if st is None:
                handle = self._handle(key)
                try:
                    st = handle.status() if handle is not None else None
                except Exception:   # noqa: BLE001
                    st = None
            row = self._row(key, st)
            if row is not None:
                out.append({**json.loads(row[8]), **json.loads(row[9])})
        return out

    def _row(self, key: str, st) -> tuple | None:
        """`key`'s row as the table holds it: (info_hash, collection, kind,
        files, bytes, uploaded, peers, state, fixed JSON, live JSON). None
        when the torrent is no longer served. The FIXED part — its entry's
        name, files, members, magnet — is encoded once while its entry
        stands (München's py-spy, 2026-12-09: the table's json.dumps 3.9 %
        of the worker's wall)."""
        stopping = key not in self._handles
        if stopping and key not in self._draining:
            return None
        meta = self._meta.get(key) or {}
        hit = self._fixed.get(key)
        if hit is None or hit[0] is not meta:
            fixed = {
                "collection": meta.get("collection"),
                "name": meta.get("name"),
                "info_hash": key,
                "files": meta.get("files"),
                "bytes": meta.get("bytes"),
                # torrent COLLECTIONS (STATUS 5l): the page groups the
                # members under their collection and offers its magnet
                "kind": meta.get("kind") or "corpus",
                "slice": meta.get("slice"),
                "magnet": meta.get("magnet"),
                "peer_hint": meta.get("peer_hint") or "",
                "members": meta.get("members") or [],
            }
            hit = self._fixed[key] = (meta, json.dumps(fixed))
        try:
            if st is None:
                raise ValueError
            paused = self._paused or stopping
            checking = getattr(st, "state", None) in (1, 2)
            seeding = bool(st.is_seeding)
            live = {"uploaded": int(st.total_upload), "peers": int(st.num_peers),
                    "seeding": seeding, "checking": checking, "paused": paused,
                    # a graceful stop under way (`drain`): finishing its transfers
                    "stopping": stopping}
            state = ("paused" if paused else "checking pieces" if checking
                     else "seeding" if seeding else "starting")
        except Exception:   # noqa: BLE001
            live, state = {"error": "no status"}, "no status"
        return (key, meta.get("collection"), meta.get("kind") or "corpus",
                _files(meta.get("files")), meta.get("bytes") if isinstance(meta.get("bytes"), int) else None,
                live.get("uploaded"), live.get("peers"), state, hit[1], json.dumps(live))

    def publish_rows(self, con, *, now: float | None = None) -> int:
        """Bring ROWS_TABLE up to date on `con`'s database, writing only the
        rows that changed — those whose status the feed refreshed, whose
        entry changed, that started or stopped — since the last publish
        (operator, 2026-12-11: "just update the changes"). The first publish
        in a process reads what the table holds and writes the difference,
        so a restart leaves no row behind. One transaction, BEGIN IMMEDIATE.
        How many rows were written or deleted."""
        t = time.time() if now is None else now
        path = _db_path(con)
        first = path != self._rows_db
        with self._lock:
            if first or self._all_dirty:
                keys = set(self._handles) | set(self._draining)
            else:
                keys = set(self._dirty)
            dirty_taken, self._dirty = self._dirty, set()
            all_taken, self._all_dirty = self._all_dirty, False
        try:
            if first:
                _ensure_rows_table(con)
                written = {r[0]: (r[1], r[2]) for r in
                           con.execute(f"SELECT info_hash, fixed, live FROM {ROWS_TABLE}")}
                keys |= set(written)
            else:
                written = self._written
                if all_taken:
                    keys |= set(written)
            upserts, deletes = [], []
            with self._lock:
                for key in keys:
                    row = self._row(key, self._status.get(key))
                    if row is None:
                        if key in written:
                            deletes.append(key)
                        continue
                    if written.get(key) != (row[8], row[9]):
                        upserts.append(row)
            con.execute("BEGIN IMMEDIATE")
            try:
                con.executemany(
                    f"INSERT INTO {ROWS_TABLE}(info_hash, collection, kind, files, bytes, uploaded, "
                    f"peers, state, fixed, live) VALUES (?,?,?,?,?,?,?,?,?,?) "
                    f"ON CONFLICT(info_hash) DO UPDATE SET collection=excluded.collection, "
                    f"kind=excluded.kind, files=excluded.files, bytes=excluded.bytes, "
                    f"uploaded=excluded.uploaded, peers=excluded.peers, state=excluded.state, "
                    f"fixed=excluded.fixed, live=excluded.live", upserts)
                con.executemany(f"DELETE FROM {ROWS_TABLE} WHERE info_hash=?", [(k,) for k in deletes])
                db.set_control(con, SEEDING_AT_KEY, repr(t))
                if first:
                    con.execute("DELETE FROM control WHERE key=?", (SEEDING_TABLE_KEY,))
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
        except BaseException:
            with self._lock:                        # looked at again next time
                self._dirty |= dirty_taken
                self._all_dirty = self._all_dirty or all_taken
            raise
        for row in upserts:
            written[row[0]] = (row[8], row[9])
        for key in deletes:
            written.pop(key, None)
        self._rows_db, self._written = path, written
        return len(upserts) + len(deletes)


def _db_path(con) -> str:
    """The file `con` writes: the rows' bookkeeping keys on it (a path,
    never a name)."""
    for row in con.execute("PRAGMA database_list"):
        if row[1] == "main":
            return str(row[2])
    return ""


def _ensure_rows_table(con) -> None:
    con.execute(f"CREATE TABLE IF NOT EXISTS {ROWS_TABLE} ("
                "info_hash TEXT PRIMARY KEY, collection TEXT, kind TEXT, files INTEGER, "
                "bytes INTEGER, uploaded INTEGER, peers INTEGER, state TEXT, "
                "fixed TEXT NOT NULL, live TEXT NOT NULL)")
    # the page's two questions: a collection's totals, its members most
    # uploaded first (`read_summary`, `read_members`)
    con.execute(f"CREATE INDEX IF NOT EXISTS idx_{ROWS_TABLE}_collection "
                f"ON {ROWS_TABLE}(collection, uploaded)")


_seeder: Seeder | None = None
_seeder_lock = threading.Lock()


def get_seeder() -> Seeder:
    global _seeder
    with _seeder_lock:
        if _seeder is None:
            _seeder = Seeder()
        return _seeder


def _float_control(con, key: str) -> float | None:
    try:
        raw = db.get_control(con, key)
        return None if raw is None else float(raw)
    except (sqlite3.Error, ValueError, TypeError):
        return None


def ask(con, *, now: float | None = None) -> None:
    """A page wants the seeding table: the worker's beat keeps it current
    for ASK_FRESH_S from now (`wanted`). The web asks at most every
    ASK_EVERY_S while a Network page streams (app/surfaces/web.py)."""
    db.set_control(con, SEEDING_ASKED_KEY, repr(time.time() if now is None else now))


def wanted(con, *, now: float | None = None) -> bool:
    """A page asked within ASK_FRESH_S: the beat publishes the rows."""
    asked = _float_control(con, SEEDING_ASKED_KEY)
    t = time.time() if now is None else now
    return asked is not None and t - asked < ASK_FRESH_S


def tick(collections, cons: dict, control_con, worker_state: str) -> None:
    """One telemetry beat: start what should be seeding, gate on the worker
    state, account uploads, and — while a page asks — bring the table up
    to date. Never raises."""
    seeder = get_seeder()
    try:
        # the annotations collections held are served like any (02 §2.10):
        # left out here, `retain` below would stop what `share.seeder.sync`
        # just published for them
        from app.share import seeder as share_seeder
        collections, cons = share_seeder.with_annotations(collections, cons)
        seeder.set_paused(worker_state not in SEEDING_STATES)
        # Stop serving what this node no longer holds, BEFORE starting what
        # it does. `collections` is the live list, so a collection whose
        # file was retired drops out here rather than seeding on until the
        # process exits.
        # Invariant 9 says a yellow/red collection without an ack is "not
        # discovered, not imported, not exchanged". Acquisition, scan and
        # archive were gated; the OUTBOUND path never consulted
        # app/engines/licensing.py at all, so this peer went on serving a corpus
        # whose terms it had not accepted. Withheld collections are
        # excluded from the live set, which both refuses to start them and
        # — via retain — stops any handle already running.
        from ..engines import licensing
        allowed = set()
        for c in collections:
            try:
                if licensing.state_for(c) != licensing.MISSING:
                    allowed.add(c.name)
            except Exception:   # noqa: BLE001 — a gate error withholds, never serves
                continue
        seeder.finish_draining()
        dropped = seeder.retain(allowed)
        if dropped:
            db.log_event(control_con, "info", "seeding",
                         f"stopped seeding {len(dropped)} torrent(s) whose "
                         f"collection this node no longer holds or may not "
                         f"exchange")
        for collection in collections:
            con = cons.get(collection.name)
            if con is None or collection.name not in allowed:
                continue
            entries = read_published(con)
            # SHARE = FALSE SERVES NOTHING (04 §4.3, 07 §7.8; the operator,
            # 2026-12-17: the Network card seeding collections the Library
            # card says are not shared). `share.seeder.sync` unpublishes a
            # snapshot's MEMBERS when sharing stops, but a corpus torrent of
            # the retired `torrent publish` (no `member`) was kept and
            # seeded here whatever the file said. Such a torrent is served
            # only while the collection wants serving, its stop graceful
            # (`drain`) as a share's stop is; its entry and .torrent stay, so
            # sharing on again serves it without hashing again (RULE 1)
            try:
                wants = share_seeder.wants_serving(collection)
            except Exception:   # noqa: BLE001 — a gate error withholds, never serves
                wants = False
            if not wants:
                legacy = [e["info_hash"] for e in entries if not e.get("member") and e.get("info_hash")]
                if legacy and seeder.drain(legacy):
                    db.log_event(con, "info", "seeding",
                                 f"[{collection.name}] share is off: its corpus torrent(s) finish the "
                                 f"transfers under way, nothing new is served")
                continue
            if seeder.settled(collection.name, entries):
                continue
            generation, whole = seeder.generation, True
            for entry in entries:
                try:
                    whole = seeder.ensure(collection, entry) and whole
                except Exception as e:   # noqa: BLE001 — one bad torrent, not the seeder
                    whole = False
                    db.log_event(con, "warn", "seeding",
                                 f"cannot seed {entry.get('name')}: {type(e).__name__}: {e}"[:300])
            if whole:
                seeder.settle(collection.name, entries, generation)
        from . import transport_torrent as tt
        if tt._session is not None:
            seeder.limit_upload(tt._session)
        statuses = seeder.statuses()
        seeder.account(statuses)
        if wanted(control_con):
            seeder.publish_rows(control_con)
    except Exception:   # noqa: BLE001 — telemetry must never kill the worker
        pass


def _published_at(con) -> tuple[float | None, float | None]:
    """When the worker last brought the rows up to date, and how long ago."""
    at = _float_control(con, SEEDING_AT_KEY)
    if at is None:
        return None, None
    return at, max(0.0, time.time() - at)


def read_table(con, max_age_s: float = 60.0) -> tuple[list[dict], float | None]:
    """Every row and the table's age; no row when it is older than
    `max_age_s` (nobody asked lately, or the worker is silent)."""
    at, age = _published_at(con)
    if at is None:
        return [], None
    if age > max_age_s:
        return [], age
    try:
        rows = con.execute(f"SELECT fixed, live FROM {ROWS_TABLE} ORDER BY rowid").fetchall()
    except sqlite3.Error:
        return [], None
    return [{**json.loads(f), **json.loads(v)} for f, v in rows], age


def read_summary(con, max_age_s: float = 60.0) -> dict:
    """The Network page's table: one group a collection — its torrents
    (the members, not the torrent-collection index), files, bytes, uploaded,
    peers, their states, and the index's magnet — summed by SQLite from the
    rows. `at` is when the worker last brought the rows up to date, `age`
    how long ago; no group when older than `max_age_s`."""
    at, age = _published_at(con)
    out = {"collections": [], "torrents": 0, "at": at,
           "age_seconds": None if age is None else round(age, 1)}
    if at is None or age > max_age_s:
        return out
    groups: dict = {}
    try:
        for name, n, files, size, up, peers, states in con.execute(
                f"SELECT collection, COUNT(*), TOTAL(files), TOTAL(bytes), TOTAL(uploaded), "
                f"TOTAL(peers), GROUP_CONCAT(DISTINCT state) FROM {ROWS_TABLE} "
                f"WHERE kind != 'collection' GROUP BY collection"):
            groups[name] = {"collection": name, "torrents": n, "files": int(files),
                            "bytes": int(size), "uploaded": int(up), "peers": int(peers),
                            "states": sorted((states or "").split(",")) if states else [],
                            "magnet": None, "peer_hint": ""}
            out["torrents"] += n
        for name, fixed in con.execute(f"SELECT collection, fixed FROM {ROWS_TABLE} "
                                       f"WHERE kind = 'collection'"):
            g = groups.setdefault(name, {"collection": name, "torrents": 0, "files": 0, "bytes": 0,
                                         "uploaded": 0, "peers": 0, "states": [],
                                         "magnet": None, "peer_hint": ""})
            out["torrents"] += 1
            if g["magnet"] is None:
                index = json.loads(fixed)
                g["magnet"], g["peer_hint"] = index.get("magnet"), index.get("peer_hint") or ""
    except sqlite3.Error:
        return out
    out["collections"] = sorted(groups.values(), key=lambda g: str(g["collection"]))
    return out


def read_members(con, collection: str | None, limit: int = 500) -> dict:
    """One collection's torrents, most uploaded first, at most `limit`, and
    how many it has — what the page shows when a group is opened."""
    try:
        rows = con.execute(f"SELECT fixed, live FROM {ROWS_TABLE} WHERE collection IS ? "
                           f"AND kind != 'collection' ORDER BY uploaded DESC LIMIT ?",
                           (collection, max(0, int(limit)))).fetchall()
        total = con.execute(f"SELECT COUNT(*) FROM {ROWS_TABLE} WHERE collection IS ? "
                            f"AND kind != 'collection'", (collection,)).fetchone()[0]
    except sqlite3.Error:
        return {"rows": [], "total": 0}
    return {"rows": [{**json.loads(f), **json.loads(v)} for f, v in rows], "total": total}
