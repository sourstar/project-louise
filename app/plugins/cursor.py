"""Container scan cursor — incremental discovery for container plugins.

DiscoverState.state_dir (reserved by base.py's own docstring for exactly
this: "a PubMed baseline+updatefiles cursor") lets a plugin remember which
container files it has already enumerated, keyed by (mtime_ns, size). An
unchanged container is skipped WITHOUT opening it — at full-PubMed scale
that turns an hour of re-parsing ~1,270 × 16 MB XML files per scan into a
stat pass, and keeps discovery's in-memory ref buffer proportional to what
actually changed instead of to the whole corpus.

Safe by construction: the orchestrator (app/engines/discovery.py) only upserts what
discover() yields and never prunes unseen documents, so skipping yields
nothing to un-know. The cursor lives beside the manifest, so wiping a
collection's data directory wipes its cursor with it.
"""
import hashlib
import json
import os
import time
import weakref
import zlib
from collections import deque
from collections.abc import Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .base import ScanStopped


def load(state_dir: Path | None, plugin: str) -> dict:
    if state_dir is None:
        return {}
    path = state_dir / f"{plugin}_scan_cursor.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


#: the third element of an entry recorded with its members — so a container
#: with NONE (a gutenberg transfer stub) is told from one recorded before
#: members were kept
MEMBERS = "members"


def signature(path: Path, members=None) -> list:
    """(mtime_ns, size) of `path`; with `members`, then MEMBERS and
    [name, mtime_ns, size] of each — the files inside a container directory
    that decide its record (gutenberg: pg<id>.rdf and the form file
    `pick_form` chose). A directory's mtime moves on a rename into it, which
    is how this platform lands every file, but NOT when a file is rewritten
    in place; the members' own stats see that (2026-10-22). A member gone is
    [name, None, None], which never equals what was recorded."""
    st = path.stat()
    sig = [st.st_mtime_ns, st.st_size]
    if members is None:
        return sig
    sig.append(MEMBERS)
    for name in members:
        try:
            m = (path / name).stat()
            sig.append([name, m.st_mtime_ns, m.st_size])
        except OSError:
            sig.append([name, None, None])
    return sig


def _members_of(entry) -> list[str] | None:
    """The member names an entry was recorded with; None for an entry
    recorded without the members rule."""
    if not isinstance(entry, list) or len(entry) < 3 or entry[2] != MEMBERS:
        return None
    return [m[0] for m in entry[3:]]


def key(path: Path, root: Path | None = None) -> str:
    """The cursor entry name for `path` — its path relative to the corpus
    root, not its bare file name.

    Keying on `path.name` is only safe while file names are unique across
    the whole corpus. That holds for pubmed (one flat directory of
    pubmed26nNNNN.xml.gz), for gutenberg (book directories) and for
    wikipedia (a dump and its index). It does NOT hold for the embedded
    plugin, whose format-v1 layout is data/{lang}/{NNN}.parquet: every
    language directory restarts the numbering, so data/de/000.parquet and
    data/tr/000.parquet shared one entry and each invalidated the other's
    signature. Nothing was ever skipped, and a ~437 MB shard was re-read on
    every scan — enough that the collection's discovery never finished.

    Relative rather than absolute, so that moving a corpus costs one
    re-examination instead of silently orphaning the whole cursor.

    A path outside the root falls back to its bare name; that is the old
    behaviour, and the callers that pass no root keep it.
    """
    if root is not None:
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            pass
    return path.name


def unchanged(cursor: dict, path: Path, root: Path | None = None, *,
              members: bool = False) -> bool:
    """True when `path` is recorded with exactly this (mtime_ns, size).

    Accepts a LEGACY entry keyed on the bare file name so that moving to
    path keys does not discard a cursor built under the old scheme — on a
    large corpus that would mean one gratuitous full re-parse (pubmed: ~1,330
    containers). The fallback is safe because it still demands an exact
    signature match, so it can only fire for the very file that wrote it;
    two different shards would need identical mtime_ns AND size to collide.
    Legacy entries are pruned as each file is re-marked.

    `members`: the caller records each container with the files inside it
    that decide its record (`Progress(..., members=True)`); the recorded
    files are stat-ed again, and an entry recorded WITHOUT them is changed
    — a cursor written before members were kept is re-examined once.
    """
    k = key(path, root)
    entry = cursor.get(k)
    if members:
        named = _members_of(entry)
        return named is not None and entry == signature(path, named)
    sig = signature(path)
    if entry == sig:
        return True
    return k != path.name and cursor.get(path.name) == sig


def _record(cursor: dict, path: Path, root: Path | None, sig: list) -> None:
    k = key(path, root)
    cursor[k] = sig
    if k != path.name:
        cursor.pop(path.name, None)     # retire the legacy entry


def mark(cursor: dict, path: Path, root: Path | None = None) -> None:
    _record(cursor, path, root, signature(path))


def mark_if_settled(cursor: dict, path: Path, started_ns: int,
                    root: Path | None = None) -> bool:
    """Remember `path` only if it was last modified BEFORE this scan began.

    The timestamp race this closes: something lands in a directory while
    the scan is reading it (or within the filesystem's timestamp
    granularity of it). Marking then stores a signature that already
    includes the change, so the next scan sees "unchanged" and skips it —
    permanently. Refusing to mark costs one re-examination next scan and
    cannot lose an update.

    Matters most for DIRECTORIES, whose size rarely moves, so mtime is
    doing all the work; container files usually change size too, which is
    why the plain mark() has served them.

    Best effort, not a guarantee: directory timestamp granularity is
    coarse (measured in-container, a file created 5 ms after its parent
    left the parent's mtime untouched), so a change landing inside that
    window can still look older than the scan. What this rules out is the
    much wider window of a scan that takes minutes. The Library's "rescan"
    button clears the cursor for everything else."""
    sig = signature(path)
    if sig[0] < started_ns:
        _record(cursor, path, root, sig)
        return True
    return False


def save(state_dir: Path | None, plugin: str, cursor: dict) -> None:
    if state_dir is None:
        return
    path = state_dir / f"{plugin}_scan_cursor.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cursor), encoding="utf-8")
    tmp.replace(path)


# ---- THE CONTENT RULE (operator, 2026-12-07; CLAUDE.md "A FILE'S CHANGE IS
# JUDGED BY ITS CONTENT, NEVER BY ITS SIZE AND TICK"; operator 2026-12-09,
# choices A then B) ---------------------------------------------------------
# A container's stat decides only WHEN to look at it; WHETHER it changed is
# its SHA-256. Beside each cursor, `<plugin>_scan_digests.json` keeps, per
# entry, the digest of the bytes the scan read, when they were hashed, and
# the container's STAMP: git's index fields beyond (mtime, size) — the inode
# and the ctime of the file, or of the directory and each member. ctime
# cannot be set back by utime() and a rename landing brings another inode,
# so any write after the record moves the stamp (Documentation/technical/
# racy-git.txt; a stamp taken within RACY_NS of a write is not trusted).
#
# - stat and stamp unchanged, not racy: skipped, no read;
# - moved: hashed now, and walked unless the bytes are the ones recorded (a
#   copy, a `touch`: the record refreshed, no walk);
# - the SCRUB (operator, 2026-12-09, choice B): what the stamp cannot see —
#   new bytes under an identical full stat, a clock set back — is caught by
#   hashing every entry the walk asks about again within VERIFY_S (a week,
#   spread by key), on one background thread paced to SCRUB_BYTES_S, never
#   in the walk's way; what it finds applies at the next scan (a mismatch is
#   walked then). Measured cost on München (2026-12-09): ~0.6–1 TB walked,
#   so ~90–140 GiB a day.

#: a digest sidecar beside each `<plugin>_scan_cursor.json`
DIGESTS = "_scan_digests.json"
#: a stamp taken this close to a write is not trusted: a file system's tick
#: is up to 2 s (FAT), 1 ns..10 ms on ext4/xfs. ZFS's ctime is COARSE (the
#: kernel's tick; München, 2026-12-09: a 120-byte file rewritten in place
#: right after its write kept its ctime_ns 20 times in 20, on every pool and
#: through overlay): a rewrite in the tick of the last write keeps the whole
#: stamp, and only this rule sees it
RACY_NS = 2_000_000_000
#: every entry the walk asks about is hashed again within a week (spread over
#: its second half by key)
VERIFY_S = 7 * 86_400
#: the scrub's read rate (operator, 2026-12-09, choice B: "≤ 50 MB/s")
SCRUB_BYTES_S = 50_000_000
_BLOCK = 8 << 20


class Interrupted(Exception):
    """The scan's stop was set while a container was being hashed."""


def _verify_after_ns(k: str) -> int:
    """This entry's scrub period: between half of VERIFY_S and all of it,
    fixed by its key, so entries recorded together come due apart."""
    half = VERIFY_S // 2
    return (half + zlib.crc32(k.encode("utf-8")) % half) * 1_000_000_000


class Pace:
    """A token bucket over bytes read: `take(n)` sleeps so the reads keep to
    `rate` bytes a second on average (the standard leaky/token bucket; one
    reader, the scrub's thread, so no lock)."""

    def __init__(self, rate: int, clock=time.monotonic, sleep=time.sleep) -> None:
        self.rate, self.clock, self.sleep = rate, clock, sleep
        self.t0, self.taken = clock(), 0

    def take(self, n: int) -> None:
        self.taken += n
        ahead = self.taken / self.rate - (self.clock() - self.t0)
        if ahead > 0:
            self.sleep(ahead)
        elif ahead < -1.0:              # idle for a while: no burst credit kept
            self.t0, self.taken = self.clock(), 0


def file_digest(path: Path, stop=None, pace: "Pace | None" = None) -> str:
    """SHA-256 of `path`'s bytes, read in blocks; `stop` is checked between
    blocks (hashlib.file_digest is the standard call, and cannot be stopped
    in a 25 GB dump)."""
    h = hashlib.sha256()
    buf = bytearray(_BLOCK)
    view = memoryview(buf)
    with open(path, "rb", buffering=0) as f:
        while True:
            n = f.readinto(buf)
            if not n:
                break
            h.update(view[:n])
            if pace is not None:
                pace.take(n)
            if n == _BLOCK and stop is not None and stop.is_set():
                raise Interrupted(str(path))    # between blocks, never for a small file
    return h.hexdigest()


def content_digest(path: Path, members=None, stop=None, pace: "Pace | None" = None) -> str:
    """The digest of what the scan reads at `path`: the file's bytes, or —
    a container recorded with its members (gutenberg's book directories) —
    each member's name and bytes, in the recorded order; a member gone
    hashes as absent, which never equals what was recorded."""
    if members is None:
        return file_digest(path, stop, pace)
    h = hashlib.sha256(MEMBERS.encode())
    for name in members:
        try:
            d = file_digest(path / name, stop, pace)
        except FileNotFoundError:
            d = "-"
        h.update(f"\0{name}\0{d}".encode("utf-8"))
    return h.hexdigest()


def _fstat(path: Path) -> tuple[int, int, int, int]:
    """(inode, size, mtime_ns, ctime_ns): git's index fields. ctime cannot be
    set back by utime(), and a rename landing brings another inode."""
    st = path.stat()
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


#: the public name: what a cache DERIVED from a container keys on where its
#: stale hit must be caught (app/engines/container_pack.py, pubmed's .md5 check)
full_stat = _fstat


def hashed(path: Path, members=None, stop=None) -> tuple[str, tuple | None, int]:
    """`content_digest`, with what lets the scan reuse it (`Progress._reuse`):
    the file's full stat when it did not move during the read, and the
    moment the read began; None for a container with members."""
    t0 = time.time_ns()
    before = _fstat(path) if members is None else None
    digest = content_digest(path, members, stop)
    if before is not None and _fstat(path) != before:
        before = None                   # written while read: not reusable
    return digest, before, t0


def sig_and_stamp(path: Path, members=None) -> tuple[list, list]:
    """`signature` and `stamp` from ONE stat of each file: a scan stats a
    gutenberg book's directory and members once, not twice."""
    st = path.stat()
    sig: list = [st.st_mtime_ns, st.st_size]
    out: list = [st.st_ino, st.st_ctime_ns]
    if members is None:
        return sig, out
    sig.append(MEMBERS)
    for name in members:
        try:
            m = (path / name).stat()
            sig.append([name, m.st_mtime_ns, m.st_size])
            out.append([m.st_ino, m.st_ctime_ns])
        except OSError:
            sig.append([name, None, None])
            out.append([None, None])
    return sig, out


def stamp(path: Path, members=None) -> list:
    """The container's STAMP: [inode, ctime_ns] of the file, or — a
    container with members — of the directory and then each member
    ([None, None] for one gone)."""
    return sig_and_stamp(path, members)[1]


def _stamp_newest(st) -> int:
    """The newest ctime a stamp records."""
    if not isinstance(st, list) or len(st) < 2:
        return 0
    newest = st[1] if isinstance(st[1], int) else 0
    for m in st[2:]:
        if isinstance(m, list) and len(m) > 1 and isinstance(m[1], int):
            newest = max(newest, m[1])
    return newest


# ---- the scrub: one background thread, paced -------------------------------
import queue as _queue      # noqa: E402
import threading as _threading  # noqa: E402

_scrub_q: "_queue.Queue[tuple]" = _queue.Queue()
_scrub_lock = _threading.Lock()
_scrub_inflight: set[tuple[str, str, str]] = set()
#: (state_dir, plugin) -> {key: (digest, stamp, hashed_at_ns)}: what the scrub
#: found, taken by the plugin's next Progress
_scrub_found: dict[tuple[str, str], dict[str, tuple[str, list, int]]] = {}
_scrub_thread: "_threading.Thread | None" = None


def _scrubber() -> None:
    pace = Pace(SCRUB_BYTES_S)
    while True:
        item = _scrub_q.get()
        try:
            sd, plugin, k, path, named, st = item
            try:
                t0 = time.time_ns()
                digest = content_digest(path, named, None, pace)
                if stamp(path, named) == st:        # not written while read
                    with _scrub_lock:
                        _scrub_found.setdefault((sd, plugin), {})[k] = (digest, st, t0)
            except OSError:
                pass                                 # gone or unreadable: the stat will say
            finally:
                with _scrub_lock:
                    _scrub_inflight.discard((sd, plugin, k))
        finally:
            _scrub_q.task_done()


def _scrub(state_dir: Path, plugin: str, k: str, path: Path, named, st: list) -> None:
    """Queue a re-hash of an entry whose stamp has not moved (a daemon thread:
    it only reads, and keeps what it finds in memory until the next scan)."""
    global _scrub_thread
    ident = (str(state_dir), plugin, k)
    with _scrub_lock:
        if ident in _scrub_inflight:
            return
        _scrub_inflight.add(ident)
        if _scrub_thread is None or not _scrub_thread.is_alive():
            _scrub_thread = _threading.Thread(target=_scrubber, name="scan-scrub", daemon=True)
            _scrub_thread.start()
    _scrub_q.put((ident[0], plugin, k, path, named, st))


def scrub_join() -> None:
    """Wait until the scrub's queue is done (tests, a pass that must see it)."""
    _scrub_q.join()


def _newest_ns(entry) -> int:
    """The newest modification time an entry's stat records."""
    if not isinstance(entry, list) or not entry:
        return 0
    newest = entry[0] if isinstance(entry[0], int) else 0
    for m in entry[3:] if _members_of(entry) is not None else ():
        if isinstance(m, list) and len(m) > 1 and isinstance(m[1], int):
            newest = max(newest, m[1])
    return newest


def load_digests(state_dir: Path | None, plugin: str) -> dict:
    if state_dir is None:
        return {}
    try:
        return json.loads((state_dir / f"{plugin}{DIGESTS}").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_digests(state_dir: Path | None, plugin: str, digests: dict) -> None:
    if state_dir is None:
        return
    path = state_dir / f"{plugin}{DIGESTS}"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(digests), encoding="utf-8")
    tmp.replace(path)


#: beside each cursor: where a container's walk had committed to, for a
#: container whose walk is long (wikipedia's dump: one language, millions of
#: pages), so an interrupted scan resumes INSIDE it (THE SCAN UNIT, below)
POSITIONS = "_scan_positions.json"
#: a position is staged at most once per this many refs taken
POSITION_EVERY = 5_000


def load_positions(state_dir: Path | None, plugin: str) -> dict:
    if state_dir is None:
        return {}
    try:
        return json.loads((state_dir / f"{plugin}{POSITIONS}").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_positions(state_dir: Path | None, plugin: str, positions: dict) -> None:
    if state_dir is None:
        return
    path = state_dir / f"{plugin}{POSITIONS}"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(positions), encoding="utf-8")
    tmp.replace(path)


def _threads() -> int:
    try:
        from app.store.config import available_cpus
        return available_cpus()
    except Exception:   # noqa: BLE001 — a bare test import: a few threads
        return 4


#: STATAHEAD (`Progress.ahead`): how many containers ahead of the scan their
#: stats are asked for, and by how many threads. Gutenberg's scan of tank's
#: HDD raidz waited ~60 % of its wall in stat, ONE at a time (München,
#: 2026-12-09: newfstatat in D state; `zpool iostat` 246 reads/s of ~30 KB,
#: ~60 per disk — a disk's latency at queue depth 1, not its throughput).
#: Sixteen threads give each disk of the vdev several reads to order at
#: once; 64 gutenberg books are ~190 stats (a directory and its two
#: members), about a second of the scan ahead at today's rate.
#: The name and the method are Lustre's statahead (the same as `fd`'s and
#: ripgrep's parallel walkers). THE STANDARD ALTERNATIVE: io_uring's
#: IORING_OP_STATX (Linux 5.6) issues the batch from one thread, without a
#: pool; it needs liburing bindings (a new dependency) and pays only when
#: sixteen threads' cost shows, which beside a disk's milliseconds it does
#: not.
AHEAD = 64
AHEAD_THREADS = 16


def _warm(path: str, members) -> None:
    """Stat `path` and its `members` only to bring their inodes into
    memory; what comes back is thrown away (STATAHEAD)."""
    try:
        os.stat(path)
    except OSError:
        return
    for name in members or ():
        try:
            os.stat(os.path.join(path, name))
        except OSError:
            pass


class Progress:
    """Incremental, commit-safe cursor persistence for a streaming scan.

    Every plugin used to save its cursor once, at the END of discover(). A
    scan interrupted by a restart (worker restarts are frequent) therefore
    lost all of its progress and re-enumerated every container next time —
    observed live as wikivec spending 18 minutes per restart re-walking
    parquet shards whose documents were already in the manifest.

    Here a container is STAGED when the plugin finishes yielding it and
    PROMOTED into the saved cursor only once the orchestrator reports
    (DiscoverState.committed) that every ref up to and including that
    container's last one is durably in the manifest. The cursor can never
    get ahead of the manifest: after any interruption the next scan skips
    exactly the containers whose rows are committed, and re-enumerates the
    one that was in flight. Promotion happens on the orchestrator's commit
    hook (DiscoverState.on_commit), which it calls after every commit — so
    the cursor file is rewritten once per commit batch, not per ref.

    The settled-time guard (mark_if_settled) is applied at staging, with
    the signature captured THEN: a container that changes between staging
    and promotion is recorded with the signature the scan actually read.
    """

    def __init__(self, state, plugin: str, *, members: bool = False, root: Path | None = None) -> None:
        self.state = state
        self.plugin = plugin
        self.members = members
        # what entries are keyed relative to: the corpus, or — a plugin's
        # derived files walked as sub-containers (wikidata's pack chunks, in
        # the cache) — the cache they live in, so two dumps' chunk files of
        # one name are two entries
        self.root = root if root is not None else state.corpus_root
        self.cursor = load(state.state_dir, plugin)
        self.digests = load_digests(state.state_dir, plugin)
        self.started_ns = time.time_ns()
        self._staged: list[tuple[int, Path, list, tuple[str, int, list, int]]] = []
        self._dirty = False
        self._pool: ThreadPoolExecutor | None = None
        self.positions = load_positions(state.state_dir, plugin)
        self._walks: dict[str, Future] = {}       # key -> the walked files' digest, hashing
        #: key -> `hashed`'s answer: what this scan read of a container
        self._known: dict[str, tuple[str, tuple | None, int]] = {}
        self._at: dict[str, list[tuple[int, Any]]] = {}   # key -> staged (at, position)
        self._positions_dirty = False
        #: keys the scrub found holding other bytes, dropped from the cursor
        #: before this scan began (`moved`)
        self._dropped: set[str] = set()
        if state.on_commit is not None:
            state.on_commit.append(self.flush)
        self._take_scrub()

    # ---- the content rule ---------------------------------------------------
    def _stop(self):
        return getattr(self.state, "stop", None)

    def _heard(self) -> None:
        """The scan's stop, heard per unchanged container (`unchanged`,
        `DiscoverState.stopped`): a walk over them yields no ref to hear it at."""
        stop = self._stop()
        if stop is not None and stop.is_set():
            raise ScanStopped()

    def _entry(self, k: str, path: Path):
        entry = self.cursor.get(k)
        return entry if entry is not None else self.cursor.get(path.name)

    def _named(self, entry) -> list[str] | None:
        return _members_of(entry) if self.members else None

    def _take_scrub(self) -> None:
        """Apply what the scrub found since the last scan: the bytes the
        same → the entry verified then; a stamp with no digest yet (a
        cursor from before digests) → its baseline; other bytes under the
        same stamp → the entry forgotten, so this scan walks it. A finding
        whose stamp is not the entry's any more is dropped: the stat moved,
        and the walk sees that by itself."""
        if self.state.state_dir is None:
            return
        with _scrub_lock:
            found = _scrub_found.pop((str(self.state.state_dir), self.plugin), None)
        for k, (digest, st, t0) in (found or {}).items():
            d = self.digests.get(k)
            if not isinstance(d, dict) or d.get("stat") != st:
                continue
            if d.get("sha256") in (None, digest):
                self.digests[k] = {**d, "sha256": digest, "verified": t0}
            else:
                self.cursor.pop(k, None)
                self.digests.pop(k, None)
                self._dropped.add(k)
            self._dirty = True

    def _racy(self, entry, d: dict) -> bool:
        """The stamp was taken within RACY_NS of a write: a second write in
        the same tick keeps every field, so it is not trusted."""
        at = int(d.get("at", d.get("verified", 0)))
        return max(_newest_ns(entry), _stamp_newest(d.get("stat"))) + RACY_NS >= at

    def _scrub_due(self, k: str, d: dict, now_ns: int) -> bool:
        last = d.get("verified") if "sha256" in d else d.get("at")
        return last is None or now_ns - int(last) >= _verify_after_ns(k)

    def _digest(self, k: str, path: Path, named) -> str | None:
        """The container's digest now, or None where it cannot be had (the
        stop, a read error): the caller then walks it, which is safe."""
        try:
            got = hashed(path, named, self._stop())
        except (Interrupted, OSError):
            return None
        self._known[k] = got
        return got[0]

    def _reuse(self, k: str, path: Path) -> str | None:
        """The digest this scan already took of `path` (by `unchanged`,
        ahead, or `resume_at`), where its full stat — inode, size, mtime,
        ctime — has not moved since and it was not racy then: one read of a
        changed container saved (architecture's review, 2026-12-09: a new
        wikipedia dump was read three times). None otherwise."""
        got = self._known.get(k)
        if got is None or got[1] is None:
            return None
        digest, st, t0 = got
        try:
            if _fstat(path) != st:
                return None
        except OSError:
            return None
        return digest if max(st[2], st[3]) + RACY_NS < t0 else None

    # ---- THE SCAN UNIT: a position inside a long container ------------------
    # A container is recorded only once walked whole. Where one walk takes
    # hours (wikipedia's dump of a language: ~7 M pages, every ref a manifest
    # read), an interrupted scan began it again at its first page. The plugin
    # stages where it is (a stream offset, a line), at most every
    # POSITION_EVERY refs; a position is promoted, like a container, once
    # every ref before it is committed, and it is kept with the DIGEST of the
    # files the walk reads — a resumed walk starts there only if they hold
    # the same bytes (the content rule). Recording the container whole
    # forgets its position.
    def _walk_digest(self, files: tuple[Path, ...]) -> Future:
        k = key(files[0], self.root)
        f = self._walks.get(k)
        if f is None:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=_threads(),
                                                thread_name_prefix=f"digest-{self.plugin}")
                weakref.finalize(self, self._pool.shutdown, wait=False, cancel_futures=True)
            stop, root, known = self._stop(), self.root, self._known

            def walk() -> str:
                out = []
                for p in files:
                    got = hashed(p, None, stop)
                    known[key(p, root)] = got
                    out.append(got[0])
                return "+".join(out)
            f = self._walks[k] = self._pool.submit(walk)
        return f

    def resume_at(self, path: Path, *also: Path):
        """Where an interrupted walk of `path` (and the files it reads with
        it, `also`) had committed to, or None: never walked, or its files'
        bytes are not the ones the position was taken over. Hashes them —
        on a thread when there is no position to check, for the positions
        the walk will stage."""
        k = key(path, self.root)
        f = self._walk_digest((path, *also))
        entry = self.positions.get(k)
        if not isinstance(entry, dict) or "sha256" not in entry:
            return None
        try:
            digest = f.result()
        except (Interrupted, OSError):
            return None
        return entry.get("position") if digest == entry["sha256"] else None

    def stage_position(self, path: Path, position, complete_at: int | None = None) -> None:
        """Every ref of `path` before `position` has been yielded (the
        plugin calls it as often as it likes; one in POSITION_EVERY refs is
        kept). Needs `resume_at` first, which starts the digest."""
        k = key(path, self.root)
        at = self.state.received if complete_at is None else complete_at
        staged = self._at.setdefault(k, [])
        if staged and at - staged[-1][0] < POSITION_EVERY:
            return
        staged.append((at, position))

    def _promote_positions(self) -> None:
        committed = self.state.committed
        for k, staged in list(self._at.items()):
            done = [p for at, p in staged if at <= committed]
            if not done:
                continue
            f = self._walks.get(k)
            if f is None or not f.done() or f.cancelled() or f.exception() is not None:
                continue                # the bytes not known yet: kept staged
            self._at[k] = [(at, p) for at, p in staged if at > committed]
            self.positions[k] = {"sha256": f.result(), "position": done[-1]}
            self._positions_dirty = True

    def ahead(self, paths: Iterable[Path]) -> Iterator[Path]:
        """`paths`, in their order, while AHEAD_THREADS threads take — up
        to AHEAD paths in advance — the stats `unchanged` will take of each:
        the container and the members its entry names (STATAHEAD, above).
        What they read is thrown away and `unchanged` takes its own stat, so
        every answer is the one the scan gives without them; only the wait
        on the disk moves off the scan's thread. The scan never waits on
        them: a path it reaches first has its stat cancelled, or finished
        by a thread to no one. Closing the walk drops what is queued."""
        it = iter(paths)
        queue: deque[tuple[Path, Future]] = deque()
        pool = ThreadPoolExecutor(max_workers=AHEAD_THREADS,
                                  thread_name_prefix=f"statahead-{self.plugin}")
        try:
            more = True
            while True:
                while more and len(queue) < AHEAD:
                    p = next(it, None)
                    if p is None:
                        more = False
                        break
                    named = self._named(self._entry(key(p, self.root), p))
                    queue.append((p, pool.submit(_warm, os.fspath(p), named)))
                if not queue:
                    return
                p, f = queue.popleft()
                f.cancel()
                yield p
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def unchanged(self, path: Path) -> bool:
        """Whether `path` holds the bytes the cursor recorded (above, "THE
        CONTENT RULE"): its stat and stamp say when to look, its digest
        whether it changed, and the scrub looks again within VERIFY_S.

        A container found unchanged yields no ref, and the orchestrator hears
        the scan's stop only at a ref: so an unchanged one raises
        `ScanStopped` once the stop is set (`_heard`). A changed one is left to
        its refs, where the stop is heard as before (2026-12-12: gutenberg's
        scan of 79k unchanged books walked on 90 s past SIGTERM)."""
        same = self._unchanged(path)
        if same:
            self._heard()
        return same

    def _unchanged(self, path: Path) -> bool:
        k = key(path, self.root)
        entry = self._entry(k, path)
        if entry is None:
            return False
        named = self._named(entry)
        if self.members and named is None:
            return False                # recorded before members were kept
        try:
            sig, st = sig_and_stamp(path, named)
        except OSError:
            return False
        # `unchanged`'s test, on the stat already taken (the legacy bare-name
        # entry included)
        stat_same = entry == sig
        now = time.time_ns()
        d = self.digests.get(k)
        d = d if isinstance(d, dict) else {}
        if stat_same and d.get("stat") in (None, st):
            if d.get("stat") is None:
                # a cursor from before stamps: its stat was the judge until
                # now; the stamp is taken here and the scrub hashes it
                d = self.digests[k] = {**d, "stat": st, "at": now}
                self._dirty = True
            elif self._racy(entry, d):
                return self._same_bytes(k, path, named, d, now, moved=False)
            if self._scrub_due(k, d, now) and self.state.state_dir is not None:
                _scrub(self.state.state_dir, self.plugin, k, path, named, st)
            return True
        return self._same_bytes(k, path, named, d, now)

    def moved(self, path: Path) -> bool:
        """THE CURSOR'S WORD TO THE DISCOVERY GATE (`DocRef.look`,
        app/rage/scan.py; architecture with the Bug session, 2026-12-09),
        asked once `unchanged(path)` has answered False: whether the
        container's bytes may differ from the ones recorded. A container
        plugin's refs carry the container's stat, so bytes that moved under
        an unchanged whole-second mtime and size (the stamp, the scrub) were
        walked here and then dropped by the gate.

        True where the cursor recorded the container's DIGEST — the scrub's
        finding included, whose entry is gone by now — unless this scan read
        its bytes and they are the recorded ones (a container still being
        written, its bytes the same). False where the cursor has no word about
        the bytes, and the gate judges the refs by their own stamps, as before:
          - an entry never recorded (a new container, a cleared cursor);
          - an entry with no digest yet. The content rule holds from a
            container's first digest on; before it the cursor itself takes the
            bytes on trust (its scrub records the first digest, compared with
            nothing), and a look at a row that never recorded a hash reads as
            changed (app/engines/discovery.py `_held_hash`) — a corpus moved to another
            drive (new inodes) in the week before its scrub was re-derived
            whole;
          - an entry recorded before members were kept (gutenberg before
            2026-10-22): re-examined for the cursor's own shape, its digest
            names members the entry no longer lists, so nothing was compared
            (tests/test_gutenberg_scan_signature.py).

        THE RESIDUAL, chosen (Bug session's review of #1318, 2026-12-09): an
        entry not yet scrubbed whose bytes are rewritten IN PLACE with the
        same size within the same mtime second is never caught — the gate
        sees its refs' stamps unchanged, and the scrub's first digest is a
        baseline compared with nothing. It closes for each entry at its first
        digest (its first walk, or its scrub within VERIFY_S of the deploy).
        Taken over the alternative, which re-derived every never-hashed row
        of a container whose stamp moved, on no evidence of a change."""
        k = key(path, self.root)
        if k in self._dropped:
            return True
        entry = self._entry(k, path)
        if entry is None or (self.members and self._named(entry) is None):
            return False
        d = self.digests.get(k)
        if not isinstance(d, dict) or d.get("sha256") is None:
            return False
        got = self._known.get(k)
        return got is None or got[0] != d["sha256"]

    def content(self, path: Path) -> tuple[str, tuple | None, int] | None:
        """What this scan read of `path` — `hashed`'s answer: its SHA-256,
        its full stat then, when the read began — for a cache DERIVED from
        the container, asked when `moved` says its bytes moved
        (app/engines/container_pack.py `ensure(content=)`: a pack built before them
        is not read). Reused where the stat has not moved since, else read
        now and kept, so `stage` does not read it again. None where it
        cannot be had (the stop, a read error) or for a container with
        members."""
        if self.members:
            return None
        k = key(path, self.root)
        if self._reuse(k, path) is None and self._digest(k, path, None) is None:
            return None
        return self._known.get(k)

    def _same_bytes(self, k: str, path: Path, named, d: dict, now: int, moved: bool = True) -> bool:
        """Hash the container now: True, and its record refreshed, if it
        holds the bytes recorded; False (walk it) otherwise. `moved`: its
        stat moved, so the record takes the new one — unless it is still
        being written, when it is looked at again next scan."""
        if "sha256" not in d:
            return False
        digest = self._digest(k, path, named)
        if digest is None or digest != d["sha256"]:
            return False
        sig, st = sig_and_stamp(path, named)
        if moved:
            if max(_newest_ns(sig), _stamp_newest(st)) >= now - RACY_NS:
                return False            # still being written: look next scan
            _record(self.cursor, path, self.root, sig)
        self.digests[k] = {"sha256": digest, "verified": now, "stat": st, "at": now}
        self._dirty = True
        return True

    def stage(self, path: Path, complete_at: int | None = None, members=()) -> None:
        """The plugin has yielded every ref of `path`. `complete_at` is the
        orchestrator's count of refs received when that happened — by
        default DiscoverState.received, which is exact when called right
        after the container's last yield resumed (the orchestrator has
        then taken exactly that many refs). `members`: under
        `Progress(..., members=True)`, the files inside `path` that decide
        its record, recorded with it (none for a stub)."""
        named = list(members) if self.members else None
        sig = signature(path, named)
        if sig[0] >= self.started_ns or any(m[1] is None or m[1] >= self.started_ns
                                            for m in sig[3:]):
            return                      # modified during the scan: re-examine next time
        k = key(path, self.root)
        # the racy rule judges the stamp against when the hash BEGAN: a
        # rewrite in the stamp's own tick (a coarse ctime: ZFS, München
        # 2026-12-09, 20 of 20) during a long hash is then still racy
        began_ns = time.time_ns()
        try:
            st = stamp(path, named)
        except OSError:
            return
        digest = self._reuse(k, path) if named is None else None
        if digest is None:
            try:
                digest = content_digest(path, named, self._stop())
            except (Interrupted, OSError):
                return                  # not known whole: re-examine next time
        try:
            if signature(path, named) != sig or stamp(path, named) != st:
                return                  # changed while hashed: re-examine next time
        except OSError:
            return
        hashed_ns = time.time_ns()
        at = self.state.received if complete_at is None else complete_at
        self._staged.append((at, path, sig, (digest, hashed_ns, st, began_ns)))

    def flush(self) -> None:
        """Promote every staged container whose last ref is committed, and
        save if anything was promoted. Called on the orchestrator's commit
        hook; safe to call any time."""
        committed = self.state.committed
        keep, promoted = [], False
        for at, path, sig, digest in self._staged:
            if at <= committed:
                _record(self.cursor, path, self.root, sig)
                k = key(path, self.root)
                self.digests[k] = {"sha256": digest[0], "verified": digest[1],
                                   "stat": digest[2], "at": digest[3]}
                self._at.pop(k, None)
                if self.positions.pop(k, None) is not None:
                    self._positions_dirty = True
                promoted = True
            else:
                keep.append((at, path, sig, digest))
        self._staged = keep
        if promoted or self._dirty:
            save(self.state.state_dir, self.plugin, self.cursor)
            save_digests(self.state.state_dir, self.plugin, self.digests)
            self._dirty = False
        self._promote_positions()
        if self._positions_dirty:
            save_positions(self.state.state_dir, self.plugin, self.positions)
            self._positions_dirty = False


def clear(state_dir: Path | None, plugin: str) -> bool:
    """Forget everything: the next scan re-examines the whole corpus.

    The cursor's signature is (mtime_ns, size) of the container or book
    directory, which catches every way this platform writes — acquisition
    always lands bytes with a rename into place, and a rename changes the
    directory. A file rewritten IN PLACE inside a book directory (an
    external mirror running `rsync --inplace`) is caught where the plugin
    records the directory's members (gutenberg since 2026-10-22); for any
    other plugin, and for anything else, this is the forced full rescan,
    wired to the Library's "rescan" button.

    EVERY cursor the plugin keeps: its own and each route's sub-cursor
    (`<plugin>-<route>_scan_cursor.json` — wikipedia walks its archive under
    `wikipedia-archive`). Clearing only the first is not "forget
    everything". Observed live 2026-09-15: wikipedia's origin moved, this
    cleared the dump cursor and left the archive's; the archive walk then
    skipped every shard as unchanged (the keys are corpus-relative), no
    archive locator was ever repaired, and the archive import — which finds
    its shards from those locators — stood still."""
    if state_dir is None:
        return False
    cleared = False
    for path in (state_dir / f"{plugin}_scan_cursor.json",
                 *state_dir.glob(f"{plugin}-*_scan_cursor.json"),
                 state_dir / f"{plugin}{DIGESTS}",
                 *state_dir.glob(f"{plugin}-*{DIGESTS}"),
                 state_dir / f"{plugin}{POSITIONS}",
                 *state_dir.glob(f"{plugin}-*{POSITIONS}")):
        try:
            path.unlink()
            cleared = True
        except OSError:          # already gone, or unremovable: nothing to forget
            pass
    return cleared
