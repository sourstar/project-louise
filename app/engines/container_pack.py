"""The CONTAINER_PACK template's one implementation (app/engines/backend.py;
docs/notes/collection-backend.md): records that are members of a container
which cannot be read at a record — a gzip XML, a SQL dump — are read from
one Parquet pack per container, built in one pass.

What every pack of the template shares, written once here (it was written
twice, in pubmed's pack and wikipedia's page_props, and fixed twice on
2026-10-30):
- FRESH by the pack's own Parquet key/value metadata: the format version,
  the container's size and mtime. A pack whose footer cannot be read is
  stale. The answer is memoised per container while its size and mtime
  stand: a footer read per record cost ~3 ms, a stat microseconds.
- ONE BUILDER across threads and processes: a thread lock, then
  `derived.building` (an advisory flock beside the pack); the others wait
  and find it fresh.
- WRITTEN WHOLE: into the writer's own temporary file, then an atomic
  replace; on any failure the temporary file goes and the error is the
  caller's.
- PLACES tried in order: a place that cannot be written (OSError) hands
  over to the next, the last one's error is raised.

A plugin gives its schema, its rows as Arrow tables, its version and its
metadata key for the version (each pack's key is kept as it was, so a pack
already built stays fresh — RULE 1: pubmed's packs cost hours).

THE CONTENT RULE (CLAUDE.md, "a file's change is judged by its content";
docs/notes/rage-scan.md, B). The size and mtime above say WHEN a pack is
looked at again — a cache of something derived. Where the scan cursor says
the container's bytes moved (app/plugins/cursor.py `Progress.moved`, the
word the discovery gate is given as `DocRef.look`), the plugin passes
`content` — what the cursor read (`Progress.content`): then a pack is fresh
only if it RECORDS that SHA-256 (`louise.source_sha256`), and any other is
rebuilt; a forced fetch would otherwise read the old bytes out of a pack
built before them, under the same size and mtime. The digest is recorded
when the container's full stat (inode, size, mtime, ctime — git's index)
is the one it was hashed at through the whole build, and that stat was
settled before the hash (racy-git): the bytes built are the bytes hashed,
with no second read. A process notices a pack another one replaced by the
pack's own inode and mtime (a pack is only ever written whole, by a
rename), at the stat the memo already paid.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Iterable

import pyarrow as pa
import pyarrow.parquet as pq

from app.plugins import cursor  # stdlib only: git's index fields, RACY_NS

SIZE_KEY = b"louise.source_size"
MTIME_KEY = b"louise.source_mtime_ns"
#: the container's SHA-256 the pack was built from, where it is known (above)
DIGEST_KEY = b"louise.source_sha256"
#: `content` for a container the cursor says moved but could not read (the
#: stop, a read error): no pack verifies, so the pack is built again
UNREAD = (None, None, 0)


def signature(origin: Path) -> tuple[int, int]:
    st = Path(origin).stat()
    return st.st_size, st.st_mtime_ns


def _identity(pack: Path) -> tuple[int, int] | None:
    """The pack file's own (inode, mtime_ns), None if it is gone: a pack is
    written whole and renamed into place, so another process's rebuild shows
    here (the cache's idle eviction too)."""
    try:
        st = os.stat(pack)
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns


def _verifies(recorded: bytes, content) -> bool:
    """A pack recording `recorded` (b"" for none) answers for `content`:
    always where no content is asked, else only that very digest."""
    return content is None or (content[0] is not None and recorded == content[0].encode())


class ContainerPack:
    """`label` names the pack in its log line ("pubmed pack"), `unit` what
    it counts ("records"), `version_key` the metadata key of its version."""

    def __init__(self, label: str, unit: str, version_key: bytes):
        self.label, self.unit, self.version_key = label, unit, version_key
        #: (str(origin), where) -> (signature, version, pack path, the pack's
        #: identity, its recorded digest) of the pack found fresh
        self.fresh: dict[tuple, tuple] = {}
        self._locks: dict[str, threading.Lock] = {}       # str(origin) -> its builders' lock
        self._guard = threading.Lock()
        #: the build in progress on this thread: the `content` it may record,
        #: and what it did record (`write`)
        self._build = threading.local()

    def metadata(self, origin: Path, version: int) -> dict[bytes, bytes]:
        size, mtime = signature(origin)
        return {self.version_key: str(version).encode(), SIZE_KEY: str(size).encode(),
                MTIME_KEY: str(mtime).encode()}

    def recorded(self, origin: Path, path: Path, version: int) -> bytes | None:
        """The digest `path` records of its container (b"" where none) if it
        is fresh by its version, size and mtime; None if it is stale."""
        if not Path(path).is_file():
            return None
        try:
            meta = pq.read_metadata(path).metadata or {}
        except Exception:   # noqa: BLE001 — a truncated pack is simply stale
            return None
        want = self.metadata(origin, version)
        if not all(meta.get(k) == v for k, v in want.items()):
            return None
        return meta.get(DIGEST_KEY, b"")

    def is_fresh(self, origin: Path, path: Path, version: int, content=None) -> bool:
        got = self.recorded(origin, path, version)
        return got is not None and _verifies(got, content)

    def write(self, origin: Path, dest: Path, schema: pa.Schema, tables: Iterable[pa.Table],
              version: int) -> int:
        """One pass: `tables` (in `schema`) into `dest`, written whole. The
        rows written; what `tables` raises (a corrupt container) is raised
        after the temporary file is gone."""
        dest = Path(dest)
        content = getattr(self._build, "content", None)
        self._build.recorded = b""
        before = self._full_stat(origin) if content is not None else None
        schema = schema.with_metadata(self.metadata(origin, version))
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")    # a writer's own (derived.building)
        writer = pq.ParquetWriter(tmp, schema, compression="zstd", compression_level=3)
        n = 0
        try:
            for t in tables:
                writer.write_table(t.replace_schema_metadata(schema.metadata))
                n += t.num_rows
            if self._built_from(content, before, origin):
                writer.add_key_value_metadata({DIGEST_KEY: content[0].encode()})
                self._build.recorded = content[0].encode()
            writer.close()
            os.replace(tmp, dest)
        except BaseException:
            try:
                writer.close()
            except Exception:   # noqa: BLE001
                pass
            tmp.unlink(missing_ok=True)
            raise
        return n

    @staticmethod
    def _full_stat(origin: Path) -> tuple | None:
        try:
            return cursor.full_stat(Path(origin))
        except OSError:
            return None

    def _built_from(self, content, before, origin: Path) -> bool:
        """The bytes this build read are the ones `content` hashed: the
        container's full stat was the hashed one, settled before the hash
        (racy-git), at the build's start and at its end."""
        if content is None or content[0] is None or content[1] is None:
            return False
        st, t0 = content[1], content[2]
        return (before == st and self._full_stat(origin) == st
                and max(st[2], st[3]) + cursor.RACY_NS < t0)

    def ensure(self, origin: Path, places: Callable[[], list[Path]], *, version: int,
               build: Callable[[Path, Path], int], where: object = None,
               ready: Callable[[Path], None] | None = None, content=None) -> Path:
        """The pack of `origin`: the first of `places()` that holds it fresh,
        else built — by `build(origin, place)` — in the first place that can
        be written. `places` is asked only when the memo has no answer: per
        record it would cost a realpath. `where` is what decides the places
        (the fast drive's place, a setting), cheap to compute, so an answer
        given under another `where` is not reused. `ready(pack)` is told of
        a pack newly confirmed or built (the plugin's caches of an older one
        go). `content`: the cursor's word that the container's bytes moved,
        with what it read of them (above, "THE CONTENT RULE"; UNREAD where
        it could not read them)."""
        from app.store import derived
        key = (str(origin), where)
        sig = signature(origin)
        with self._guard:
            hit = self.fresh.get(key)
        # the pack still THERE, and the one confirmed: the cache evicts an
        # idle pack (app/store/derived.py `evict_idle`, operator 2026-11-14: "only
        # upon need") and another process may have rebuilt it — a stat, not
        # the footer read the memo saves
        if (hit is not None and hit[0] == sig and hit[1] == version
                and _identity(Path(hit[2])) == hit[3] and _verifies(hit[4], content)):
            derived.used(Path(hit[2]))
            return Path(hit[2])
        places = list(places())
        for pack in places:
            got = self.recorded(origin, pack, version)
            if got is not None and _verifies(got, content):
                return self._remember(key, sig, version, pack, ready, got)
        with self._guard:
            lock = self._locks.setdefault(str(origin), threading.Lock())
        err: OSError | None = None
        with lock:                                    # threads here, then every process
            for pack in places:
                got = self.recorded(origin, pack, version)
                if got is not None and _verifies(got, content):
                    return self._remember(key, sig, version, pack, ready, got)
            for pack in places:
                t0 = time.monotonic()
                try:
                    with derived.building(pack):
                        got = self.recorded(origin, pack, version)
                        if got is not None and _verifies(got, content):
                            return self._remember(key, sig, version, pack, ready, got)
                        self._build.content = content
                        try:
                            n = build(origin, pack)
                        finally:
                            self._build.content = None
                except OSError as e:                  # cannot be written here: the next place
                    err = e
                    continue
                print(f"[{self.label}] built {pack.name} ({n} {self.unit}, "
                      f"{pack.stat().st_size >> 20} MiB) in {time.monotonic() - t0:.1f}s",
                      file=sys.stderr, flush=True)
                return self._remember(key, signature(origin), version, pack, ready,
                                      getattr(self._build, "recorded", b""))
        raise err if err is not None else OSError(f"no place to build the {self.label} of {origin}")

    def _remember(self, key: tuple, sig, version: int, pack: Path, ready,
                  recorded: bytes = b"") -> Path:
        entry = (sig, version, str(pack), _identity(pack), recorded)
        with self._guard:
            known = self.fresh.get(key) == entry
            self.fresh[key] = entry
        if not known and ready is not None:
            ready(pack)
        from app.store import derived
        derived.used(pack)
        return pack
