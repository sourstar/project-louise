"""Container scan cursor — incremental discovery for container plugins.

DiscoverState.state_dir (reserved by base.py's own docstring for exactly
this: "a PubMed baseline+updatefiles cursor") lets a plugin remember which
container files it has already enumerated, keyed by (mtime_ns, size). An
unchanged container is skipped WITHOUT opening it — at full-PubMed scale
that turns an hour of re-parsing ~1,270 × 16 MB XML files per scan into a
stat pass, and keeps discovery's in-memory ref buffer proportional to what
actually changed instead of to the whole corpus.

Safe by construction: the orchestrator (app/discovery.py) only upserts what
discover() yields and never prunes unseen documents, so skipping yields
nothing to un-know. The cursor lives beside the manifest, so wiping a
collection's data directory wipes its cursor with it.
"""
import hashlib
import json
import time
import weakref
import zlib
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any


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
# choice A) ---------------------------------------------------------------
# A container's (mtime_ns, size) decides only WHEN to look at it again; WHETHER
# it changed is its SHA-256. Beside each cursor, `<plugin>_scan_digests.json`
# keeps, per entry, the digest of the bytes the scan read and when they were
# last hashed. An entry is skipped on its stat alone only while (1) its stat
# is unchanged, (2) it is not RACY — modified within RACY_NS of being hashed,
# where a second write in the same tick keeps the stat — and (3) it was
# hashed within its VERIFY period; otherwise it is hashed, and skipped only
# if the bytes are the ones recorded. A stat that moved over identical bytes
# (a copy, a `touch`) is refreshed and costs no walk.
#
# The standard: git's index — the stat as a cache of the content hash, with
# the "racy git" rule (Documentation/technical/racy-git.txt). Git trusts an
# unchanged, non-racy stat for ever; the content rule does not, so every
# entry is hashed again within VERIFY_S (one day, spread by key so a corpus
# recorded in one scan is not hashed in one), as a scrub is (ZFS, btrfs).
# The hashing runs on threads (hashlib releases the GIL), up to the CPUs
# this process may use, ahead of the walk.

#: a digest sidecar beside each `<plugin>_scan_cursor.json`
DIGESTS = "_scan_digests.json"
#: an entry whose bytes are this close to being hashed is hashed again: a
#: file system's tick is up to 2 s (FAT), 1 ns..10 ms on ext4/xfs
RACY_NS = 2_000_000_000
#: every entry is hashed again within a day (spread over the second half of it)
VERIFY_S = 86_400
#: hashed AHEAD only up to this size: a container the walk may not reach (a
#: superseded dump still in the corpus, a language the node does not hold)
#: costs no read; a bigger one is hashed when the walk asks about it
AHEAD_MAX = 1 << 30
_BLOCK = 8 << 20


class Interrupted(Exception):
    """The scan's stop was set while a container was being hashed."""


def _verify_after_ns(k: str) -> int:
    """This entry's verification period: between half a day and a day,
    fixed by its key, so entries recorded together come due apart."""
    half = VERIFY_S // 2
    return (half + zlib.crc32(k.encode("utf-8")) % half) * 1_000_000_000


def file_digest(path: Path, stop=None) -> str:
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
            if n == _BLOCK and stop is not None and stop.is_set():
                raise Interrupted(str(path))    # between blocks, never for a small file
    return h.hexdigest()


def content_digest(path: Path, members=None, stop=None) -> str:
    """The digest of what the scan reads at `path`: the file's bytes, or —
    a container recorded with its members (gutenberg's book directories) —
    each member's name and bytes, in the recorded order; a member gone
    hashes as absent, which never equals what was recorded."""
    if members is None:
        return file_digest(path, stop)
    h = hashlib.sha256(MEMBERS.encode())
    for name in members:
        try:
            d = file_digest(path / name, stop)
        except FileNotFoundError:
            d = "-"
        h.update(f"\0{name}\0{d}".encode("utf-8"))
    return h.hexdigest()


def _fstat(path: Path) -> tuple[int, int, int, int]:
    """(inode, size, mtime_ns, ctime_ns): git's index fields. ctime cannot be
    set back by utime(), and a rename landing brings another inode."""
    st = path.stat()
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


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
        from app.config import available_cpus
        return available_cpus()
    except Exception:   # noqa: BLE001 — a bare test import: a few threads
        return 4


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
        self._staged: list[tuple[int, Path, list, tuple[str, int]]] = []
        self._dirty = False
        self._ahead: dict[str, Future] = {}
        self._pool: ThreadPoolExecutor | None = None
        self.positions = load_positions(state.state_dir, plugin)
        self._walks: dict[str, Future] = {}       # key -> the walked files' digest, hashing
        #: key -> `hashed`'s answer: what this scan read of a container
        self._known: dict[str, tuple[str, tuple | None, int]] = {}
        self._at: dict[str, list[tuple[int, Any]]] = {}   # key -> staged (at, position)
        self._positions_dirty = False
        if state.on_commit is not None:
            state.on_commit.append(self.flush)
        self._hash_ahead()

    # ---- the content rule ---------------------------------------------------
    def _stop(self):
        return getattr(self.state, "stop", None)

    def _entry(self, k: str, path: Path):
        entry = self.cursor.get(k)
        return entry if entry is not None else self.cursor.get(path.name)

    def _named(self, entry) -> list[str] | None:
        return _members_of(entry) if self.members else None

    def _due(self, k: str, entry, now_ns: int) -> bool:
        """Hashed again this scan, whatever its stat says: no digest yet
        (a cursor written before digests), racy, or past its period."""
        d = self.digests.get(k)
        if not isinstance(d, dict) or "sha256" not in d:
            return True
        verified = int(d.get("verified", 0))
        return (_newest_ns(entry) + RACY_NS >= verified
                or now_ns - verified >= _verify_after_ns(k))

    def _hash_ahead(self) -> None:
        """Hash every entry due this scan on threads, ahead of the walk
        (CLAUDE.md: multi-threading is a must); `unchanged` takes the
        answer, or hashes in place a container the walk reaches first."""
        if self.root is None or not self.cursor:
            return
        now = time.time_ns()
        due = [(k, e) for k, e in self.cursor.items()
               if self._due(k, e, now) and not (isinstance(e, list) and len(e) > 1
                                                 and isinstance(e[1], int) and e[1] > AHEAD_MAX
                                                 and _members_of(e) is None)]
        if not due:
            return
        self._pool = ThreadPoolExecutor(max_workers=min(len(due), _threads()),
                                        thread_name_prefix=f"digest-{self.plugin}")
        weakref.finalize(self, self._pool.shutdown, wait=False, cancel_futures=True)
        stop, members = self._stop(), self.members
        for k, e in due:
            named = _members_of(e) if members else None
            self._ahead[k] = self._pool.submit(hashed, self.root / k, named, stop)

    def _digest(self, k: str, path: Path, named) -> str | None:
        """The container's digest now, or None where it cannot be had (the
        stop, a read error): the caller then walks it, which is safe."""
        f = self._ahead.pop(k, None)
        try:
            got = f.result() if f is not None and not f.cancel() else hashed(path, named, self._stop())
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

    def _remember(self, k: str, digest: str, at_ns: int) -> None:
        self.digests[k] = {"sha256": digest, "verified": at_ns}
        self._dirty = True

    def unchanged(self, path: Path) -> bool:
        """Whether `path` holds the bytes the cursor recorded: its stat
        says when to look (above, "THE CONTENT RULE"), its digest whether
        it changed."""
        k = key(path, self.root)
        entry = self._entry(k, path)
        if entry is None:
            return False
        stat_same = unchanged(self.cursor, path, self.root, members=self.members)
        now = time.time_ns()
        d = self.digests.get(k)
        if stat_same and not self._due(k, entry, now):
            self._ahead.pop(k, None)
            return True
        named = self._named(entry)
        if self.members and named is None:
            return False                # recorded before members were kept
        digest = self._digest(k, path, named)
        if digest is None:
            return False
        if not isinstance(d, dict) or "sha256" not in d:
            # a cursor written before digests: its stat was the judge until
            # now, and these bytes are its baseline from here on
            if not stat_same:
                return False
            self._remember(k, digest, now)
            return True
        if digest != d["sha256"]:
            return False
        if not stat_same:
            # the same bytes under a new stat (a copy, a touch): refreshed,
            # not walked
            sig = signature(path, named)
            if sig[0] >= now - RACY_NS:
                return False            # still being written: look next scan
            _record(self.cursor, path, self.root, sig)
        self._remember(k, digest, now)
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
        self._ahead.pop(k, None)
        digest = self._reuse(k, path) if named is None else None
        if digest is None:
            try:
                digest = content_digest(path, named, self._stop())
            except (Interrupted, OSError):
                return                  # not known whole: re-examine next time
        if signature(path, named) != sig:
            return                      # changed while hashed: re-examine next time
        hashed_ns = time.time_ns()
        at = self.state.received if complete_at is None else complete_at
        self._staged.append((at, path, sig, (digest, hashed_ns)))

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
                self.digests[k] = {"sha256": digest[0], "verified": digest[1]}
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
