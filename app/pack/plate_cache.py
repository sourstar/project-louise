"""THE PLATES READ ONCE (München, 2026-12-02: met.next's records build read
each image from tank twice — once in the parse for its hash, once for the
shard's figures container — and the ARC, 16 GiB, served about half of the
second read: a Met shard's plates are ~15.6 GB, the size of the ARC).

A parse child, right after a record of a plugin that asks for it
(`PLATE_CACHE`), reads the record's plates ONE AT A TIME — fetch read them a
moment before, so the reads come from the ARC, not the disks — and keeps
each under the fast cache (`derived.place(KIND, the corpus)`, named derived
data, invariant 6) as a file named by its sha256. The figures container is
written from there (`get`), every plate verified by its hash as it is
spooled (`hold.figures.FrameSpool.add`), and a shard's plates are dropped
once its container is whole (`drop`); the build's end removes what is left
(`clear`). A plate not kept — no fast cache named, too little room, a plate
the child could not read — is read from the origin as before.

NOTHING KEPT where the slice's containers are already in the SHARD
(2026-12-12, the Met's weekly snapshot: ~0.86 TB kept to be thrown away):
each part's container is then carried whole, or written from the SHARD's
own frames, and only a plate new to its part is read — from the origin
(app/pack/build.py `NO_PLATE_CACHE`, `_figures_of_part`).

The standard, written down: a content-addressed store (git's objects, the
CAS of a build cache) is what this is, with the file system as its index.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

KIND = "build-plates"
#: the fast cache's share kept free: a plate is not kept below it
FREE = 0.10


#: the spool's folder under a build's plate cache (`spool_dir`)
SPOOL = ".spool"


def spool_dir(d: Path | None) -> Path | None:
    """Where a part's figures spool (`hold.figures.FrameSpool`, an unnamed
    file) is kept: under this build's plate cache on the fast drive, where
    that drive keeps `config.FIGURE_SPOOL_RESERVE_GIB` free above the plates'
    own floor (FREE); None otherwise, and the spool stays beside the pack as
    before.

    München, 2026-12-25, the Met's update: the origin's images, the spool and
    the container all on ssd3 (one vdev; 5.5 k reads and 7.3 k writes a
    second, ~11 KB each, r_await 6.8 ms, %util 88) while the fast cache sat
    on ssd5. A new plate is read from the origin, written to the spool, read
    back and written to the container: two of those four now land on the
    fast drive. The spool is derived scratch, gone when its file closes."""
    if d is None:
        return None
    from app.store import config
    s = Path(d) / SPOOL
    try:
        s.mkdir(parents=True, exist_ok=True)
        u = shutil.disk_usage(s)
    except OSError:
        return None
    return s if u.free - FREE * u.total >= config.FIGURE_SPOOL_RESERVE_GIB * 2 ** 30 else None


def place(collection) -> Path | None:
    """The cache for `collection`'s plates, keyed on its corpus's physical
    identity; None where the node names no fast cache."""
    from app.store import derived
    corpus = getattr(collection, "corpus_dir", None)
    return derived.place(KIND, Path(corpus)) if corpus else None


def _path(d: Path, digest: str) -> Path:
    from app.hold.figures import bare
    h = bare(digest)
    return d / h[:2] / h


def room(d: Path) -> bool:
    """The drive holding `d` keeps FREE of itself free."""
    try:
        u = shutil.disk_usage(d if d.exists() else d.parent if d.parent.exists() else d.anchor)
    except OSError:
        return False
    return u.free > FREE * u.total


def put(d: Path, digest: str, data: bytes) -> bool:
    """Keep one plate (written to a name of this process's own, renamed
    whole); False where it was not kept."""
    p = _path(d, digest)
    if p.is_file():
        return True
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if not room(p.parent):
            return False
        tmp = p.with_name(f".{p.name}.{os.getpid()}.part")
        tmp.write_bytes(data)
        os.replace(tmp, p)
        return True
    except OSError:
        return False


def get(d: Path | None, digest: str) -> bytes | None:
    """The plate kept under `digest`, its bytes checked against it; None
    where it is not kept or does not match (it is then read from the origin)."""
    import hashlib

    from app.hold.figures import bare
    if d is None:
        return None
    try:
        data = _path(d, digest).read_bytes()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == bare(digest) else None


def drop(d: Path | None, digests) -> None:
    if d is None:
        return
    for h in digests:
        try:
            _path(d, h).unlink()
        except OSError:
            pass


def clear(d: Path | None) -> None:
    """What a build left: removed at its end (each plate can be read again
    from the origin)."""
    if d is not None and d.is_dir():
        shutil.rmtree(d, ignore_errors=True)


def keep_record(plugin, row: dict, plates: dict[str, str], d: Path | None) -> int:
    """A parse child's part: the record's plates, one read each, kept. The
    count kept; a plate that cannot be read or kept is left to the origin."""
    if d is None or not plates or not getattr(plugin, "PLATE_CACHE", False):
        return 0
    from app.engines import plugin_io
    kept = 0
    for digest, href in plates.items():
        if _path(d, digest).is_file():
            kept += 1
            continue
        try:
            for h, data in plugin_io.figure_items(plugin, row, {digest: href}):
                kept += put(d, h, data)
        except Exception:   # noqa: BLE001 — the container pass reads it from the origin, as before
            continue
    return kept
