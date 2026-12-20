"""Advisory single-writer claim for acquisition.

`louise hold records fetch` and the background worker can both call
run_acquisition on the same collection with nothing preventing overlap. Two
processes would then race on the same `.part` files and on os.replace, and
both would burn origin bandwidth fetching identical bytes — the opposite of
the etiquette the transfer manager exists to enforce.

The race pre-dates P0.7, but P0.7 widens it: the delta gate is now evaluated
once up front rather than immediately before each file, so the overlap window
grows from "the same file happened to be next in both processes" to "the whole
pending list".

ADVISORY, not a lock. It lives in the existing `control` table (Tier 3:
runtime state, ephemeral, never desired state — CLAUDE.md invariant 10), holds
pid + timestamp, and goes stale on its own so a hard-killed process cannot
wedge acquisition forever. A stale claim is simply taken over. This is the same
posture as the coordinator leases in architecture-v2.md §7: collisions are made
harmless rather than impossible.

A CLAIM NAMES THE BOOT IT WAS MADE IN (2026-11-26, München's D6): the worker
a hardware reset killed held the claim, 179 s old, and its successor's
startup fetch was refused for the rest of the 300 s. A claim of another boot
of the host's kernel (`boot_id`) has a dead holder for certain, whatever its
age; one that names no boot (made before this) is judged by its age alone.
WITHIN ONE BOOT ITS AGE IS THE BOOT'S OWN CLOCK (`uptime`, CLOCK_BOOTTIME:
the same in every runc container, never stepped): a wall clock stepped back
made a live claim read as stale, and another process took it while its
holder fetched (the third read, run). The wall clock (`ts`) dates a claim
that names no boot, and is kept for whoever reads the row.

ONE WRITER AT A TIME: the claim's lock is an flock (`acquisition_claim`); its
row is renewed and given back only where it is still the holder's own (one
compare-and-set statement).

THE CLAIM IS AN FLOCK (2026-11-26, the standard written down here before):
`acquire.lock` beside the manifest, as the collection's write lock is
(app/hold/lock.py) — the kernel drops it with its holder, so a dead holder
is known at once, a reset or an OOM kill alike, and a live holder's lock is
never taken. The row stays, for who holds it: the Library card's "in
progress", a refusal's words, the timing of a refused fetch's retry.
"""
import fcntl
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from ..store import db

CLAIM_KEY = "acquire_claim"
# Generous relative to a fetch loop iteration, short enough that a killed
# process never blocks the next run for long.
STALE_AFTER_SECONDS = 300
_REFRESH_EVERY = 60


class AcquisitionBusy(RuntimeError):
    """Another live process is already acquiring for this collection.
    `retry_in`: the seconds until its claim goes stale, if it is not renewed
    (the caller asks again then: a refusal is a deferral, never a failure)."""

    def __init__(self, message: str, retry_in: float = float(STALE_AFTER_SECONDS), *,
                 holder: str = "", held_for: int = 0) -> None:
        super().__init__(message)
        self.retry_in = max(1.0, float(retry_in))
        self.holder = holder
        self.held_for = held_for


def boot_id() -> str | None:
    """THIS BOOT of the host's kernel (`/proc/sys/kernel/random/boot_id`): the
    same in every container a runc runtime (Docker, the node's) starts on the
    host, another after every boot. None where it cannot be read. Under a
    runtime with a kernel of its own (gVisor, Kata) each sandbox has its own:
    every writer of a manifest is on one kernel already (invariant 6, /data is
    a local filesystem), and a node that ran its passes in such sandboxes —
    or in LXC/Incus containers (TrueNAS "Instances"), whose liblxc gives each
    its own — would have to drop this rule."""
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
            got = f.read().strip()
    except OSError:
        return None
    return got or None


def uptime() -> float | None:
    """Seconds since this boot of the host's kernel (CLOCK_BOOTTIME: shared by
    every container of the host, never stepped, counting a suspend). None
    where it cannot be read."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError, ValueError):
        return None


def read_claim(con) -> dict | None:
    raw = db.get_control(con, CLAIM_KEY)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _me() -> str:
    """This process on this host: the pid AND its PID namespace
    (`model_pins.process_tag`). A pid alone names a process only inside its
    container, and the worker and a supervised `hold records fetch` pass
    can each be pid 1 in their own: each read the other's claim as its own
    and both fetched the same pending list (the cross-container collision
    #582 fixed for leases and pins, 2026-11-12)."""
    from ..engines import model_pins
    return model_pins.process_tag()


def _mine(claim: dict | None) -> bool:
    """Is `claim` this process's? A claim from before the tag (pid only) is
    read as `pid N`, which the tag of a process outside a namespace equals."""
    if not claim:
        return False
    return claim.get("holder", f"pid {claim.get('pid')}") == _me()


def _record(source_id: str, now: float, locked: bool = False) -> str:
    """The claim's row. `locked`: its writer holds `acquire.lock` — a row that
    says so is dead the moment another process takes the lock, whatever its
    age (the seventh read, run: a holder SIGKILLed in the same boot refused
    its successor for 305 s with the lock already free)."""
    return json.dumps({"pid": os.getpid(), "holder": _me(), "ts": now, "source_id": source_id,
                       "boot": boot_id(), "up": uptime(), **({"lock": True} if locked else {})})


#: the lock files this process holds now (`acquisition_claim`), by path, with
#: their descriptors and the corpus each pass writes (its `scope`): a renewal
#: keeps saying so (`refresh_claim`), and a fetch's rsync is handed its own
#: (`passing_locks`)
_held_fds: dict[str, tuple[int, "tuple[Path, ...] | None"]] = {}
_fds_lock = threading.Lock()


@contextmanager
def passing_locks(writes: "Path | None" = None):
    """The descriptor of the lock whose pass writes `writes`, for a child that
    WRITES the corpus to inherit (`subprocess.Popen(pass_fds=...)`): an flock
    belongs to its open file description, so the lock then lives as long as
    the last writer — a holder SIGKILLed while its rsync writes a `.part`
    `--inplace` leaves the lock held until that rsync ends, and no successor
    starts a second one on the same file (the seventh read, run). ONLY that
    pass's lock (the eighth read, run: handed every lock the process held, an
    orphaned rsync of one collection kept every other collection's lock after
    the worker died, and their fetches waited for it); a lock taken with no
    scope goes to every writer, as nothing tells which it is. Held while the
    child is started, so no descriptor is closed under it."""
    from pathlib import Path
    target = Path(writes).resolve() if writes is not None else None
    with _fds_lock:
        yield tuple(fd for fd, scopes in _held_fds.values()
                    if scopes is None or (target is not None and any(target.is_relative_to(s) for s in scopes)))


def held_elsewhere(manifest_path) -> str | None:
    """Who fetches into the collection whose manifest is `manifest_path`, if
    ANOTHER process does: its `acquire.lock` held (the kernel's word: a held
    lock is a live holder), or, for a process that takes no lock, a fresh row
    of its claim. None where none does, or where the holder is this process
    (the worker's own fetch, which its caller stops itself). Takes the lock
    shared for an instant, never the row: read-only for the claim, so a
    fetch starting in that instant is refused once and retries as any busy
    one does (München, 2026-12-02: a forget ran while met's fetch ran, and
    the fetch made the forgotten collection's origin again)."""
    from pathlib import Path
    path = Path(manifest_path).parent / ACQUIRE_LOCK
    with _fds_lock:
        if str(path) in _held_fds:
            return None
    holder = None
    if path.is_file():
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            fd = None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BlockingIOError:
                holder = "a process holding its acquire.lock"
            except OSError:
                pass
            finally:
                os.close(fd)
    claim = None
    if Path(manifest_path).is_file():
        try:
            con = sqlite3.connect(Path(manifest_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
            # rows by name, as every manifest connection reads them (`db.get_control`):
            # a plain tuple crashed the forget's dry run on the node (2026-12-07, gutenberg)
            con.row_factory = sqlite3.Row
            try:
                claim = read_claim(con)
            finally:
                con.close()
        except sqlite3.Error:
            claim = None
    if claim and (holder is not None or _is_live(claim, time.time())):
        return str(claim.get("holder") or f"pid {claim.get('pid')}")
    return holder


def _age(claim: dict, now: float) -> float:
    """How old `claim` is: on the boot's own clock where it was made in this
    boot (`uptime`: never stepped), on the wall clock otherwise."""
    made_in, this = claim.get("boot"), boot_id()
    up, up_now = claim.get("up"), uptime()
    if made_in and this and made_in == this and isinstance(up, (int, float)) and up_now is not None \
            and up_now >= float(up):
        return up_now - float(up)
    # another boot, no boot named, or a boot clock that reads it in the future
    # (a time namespace — CRIU): the wall clock's word
    return now - float(claim.get("ts", 0))


def held(claim: dict | None, now: float | None = None) -> bool:
    """Is `claim` held — by any process, this one included: not stale, and
    made in this boot of the host where it names one? THE one reading of a
    claim's life (the Library card's "in progress" reads it too)."""
    if not claim:
        return False
    now = time.time() if now is None else now
    made_in, this = claim.get("boot"), boot_id()
    if made_in and this and made_in != this:
        # MADE IN ANOTHER BOOT: its holder is dead for certain, whatever its age
        return False
    return _age(claim, now) <= STALE_AFTER_SECONDS      # stale: the holder died or hung


def _is_live(claim: dict | None, now: float) -> bool:
    """Held by ANOTHER process: what refuses this one."""
    return held(claim, now) and not _mine(claim)


def busy_for(con, now: float | None = None) -> float | None:
    """The seconds until another process's live claim goes stale if it is not
    renewed (a little more), or None when no other process holds one: what a
    refused fetch reads before it is asked again — never a fetch, never a scan,
    while a live holder renews (the read of 2026-11-26: a holder renewing
    every 60 s cost a full discovery every five minutes)."""
    now = time.time() if now is None else now
    claim = read_claim(con)
    if not _is_live(claim, now):
        return None
    return max(1.0, STALE_AFTER_SECONDS - _age(claim, now) + 5)


_HOLDER_IS = ("CASE WHEN json_valid(value) THEN json_extract(value, '$.holder') END = ?")


def _set_if_mine(con, value: str) -> bool:
    """Write `value` to the claim's row only where the claim is this
    process's: one statement, so nothing taken meanwhile is overwritten."""
    cur = con.execute(f"UPDATE control SET value=? WHERE key=? AND {_HOLDER_IS}", (value, CLAIM_KEY, _me()))
    return bool(cur.rowcount)


#: the file beside the manifest whose flock IS the acquisition's claim (`acquisition_claim`)
ACQUIRE_LOCK = "acquire.lock"


def lock_path(con) -> "Path | None":
    """`acquire.lock` beside the manifest `con` is open on; None where it has
    no file (an in-memory database)."""
    from pathlib import Path
    try:
        row = con.execute("PRAGMA database_list").fetchone()
        f = row[2] if row else ""
    except Exception:   # noqa: BLE001 — no file: the row alone, as before
        return None
    return Path(f).parent / ACQUIRE_LOCK if f else None


def _busy(source_id: str, existing: dict | None, now: float, why: str, retry_in: float) -> AcquisitionBusy:
    holder = str((existing or {}).get("holder") or f"pid {(existing or {}).get('pid', '?')}")
    age = int(_age(existing, now)) if existing else 0
    return AcquisitionBusy(f"{source_id}: acquisition already running in {holder} ({why}). Wait for it to "
                           f"finish, or re-run once it has.", retry_in=retry_in, holder=holder, held_for=age)


@contextmanager
def acquisition_claim(con, source_id: str, force: bool = False, scope=None):
    """Claim acquisition for `source_id`, or raise AcquisitionBusy.

    THE CLAIM IS AN FLOCK on `acquire.lock` beside the manifest (the standard
    this module's docstring wrote down, taken 2026-11-26 after six reads of
    staleness rules: a dead holder's claim refused its successor for its 300 s
    — D6 — and a live holder's could be taken after renewals that failed). The
    kernel drops it with its holder, a crash or a reset alike, so a held lock
    IS a live holder, and one is never taken. The row (`CLAIM_KEY`) is kept,
    renewed by the holder: a fresh row of another process refuses too (one
    that takes no lock, from before this), and it says who holds it — the
    Library's "in progress", a refusal's words, the retry's timing
    (`busy_for`). Where the manifest has no file the row alone decides, as
    before. `force` takes the row without the lock, as before — and over a
    live holder's: its renewals then match no row, and the Library shows the
    forcing process (no caller in app/ passes it; kept for the command line).

    `scope`: where the pass writes — a path or several (its corpus, and its
    staging area where `.part` files land: `engine._staging_target`) — its
    writers are handed this lock and no other (`passing_locks`).

    Released on the way out even if the body raises."""
    path = lock_path(con)
    fd = None
    if path is not None:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            fd = None
            if not force:
                existing = read_claim(con)
                now = time.time()
                raise _busy(source_id, existing, now, "its lock is held: the kernel drops it with its holder",
                            busy_for(con, now) or float(STALE_AFTER_SECONDS))
        except OSError:
            # a filesystem that will not lock (never /data, invariant 6): the
            # row alone decides, as before, and the descriptor is not leaked
            os.close(fd)
            fd = None
    try:
        now = time.time()
        # ...AND A FRESH ROW OF ANOTHER PROCESS refuses too: a process that
        # takes no lock (one from before this, during a deploy) is told by its
        # row alone, aged as before (`_is_live`: the boot's clock, another boot
        # dead). A row whose writer said it held the lock is dead once the lock
        # is ours. Read without the write lock: a refusal on a busy manifest is
        # said at once (the fourth read)
        existing = read_claim(con)
        dead_holder = fd is not None and bool((existing or {}).get("lock"))
        if not force and not dead_holder and _is_live(existing, now):
            raise _busy(source_id, existing, now, f"claimed {int(_age(existing, now))}s ago",
                        STALE_AFTER_SECONDS - _age(existing, now) + 5)
        # the lock ours, the row no other's: written (one statement; no other
        # process that locks writes it meanwhile)
        db.set_control(con, CLAIM_KEY, _record(source_id, now, locked=fd is not None))
    except BaseException:
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
        raise
    if fd is not None:
        from pathlib import Path
        scopes = None if scope is None else tuple(
            Path(s).resolve() for s in ((scope,) if isinstance(scope, (str, os.PathLike)) else scope))
        with _fds_lock:
            _held_fds[str(path)] = (fd, scopes)
    try:
        yield
    finally:
        try:
            _set_if_mine(con, "")
        except sqlite3.Error:
            # the manifest busy past its timeout, or worse: the row goes stale by
            # itself; the lock below is let go all the same, and the pass's own
            # result or error stands (the fourth read, run)
            pass
        finally:
            # LET GO WHATEVER THE ROW'S WRITE DID (the seventh read, run: any
            # other error there kept the lock for the process's life, and every
            # later fetch of it was refused)
            if fd is not None:
                with _fds_lock:
                    _held_fds.pop(str(path), None)
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    finally:
                        os.close(fd)


def refresh_claim(con, source_id: str, last_refresh: float) -> float:
    """Keep a long-running acquisition's claim from going stale under it.
    Returns the (possibly unchanged) last-refresh timestamp. Renews only a
    claim that is still this process's (`_set_if_mine`)."""
    now = time.time()
    if 0 <= now - last_refresh < _REFRESH_EVERY:
        return last_refresh           # a clock stepped back refreshes at once
    path = lock_path(con)
    _set_if_mine(con, _record(source_id, now, locked=path is not None and str(path) in _held_fds))
    return now
