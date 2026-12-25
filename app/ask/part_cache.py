"""Per-part facts a search needs, read from a part ONCE (app/ask/works.py's
edition facts, app/ask/figures.py's plate placement).

gutenberg's parts are zstd frames, not Parquet: one record cannot be read
by column, and a search that met ten records decompressed and split their
frames every time (München, 2026-10-22: the edition choice 173 ms of 229,
the plates 1.3 s of a 10 s search). A `PartCache` keeps what a kind needs
of every record of a part in one JSON file named by the kind's version and
the part's ROOT — a new version of the part is another file, a change to
the rule that wrote it another name (invariant 3), so a file is never
stale — on the fast drive when one is named (invariant 6, app/store/derived.py).

A part without its file yet is queued and built by one background thread;
the search does the work for its own records as before and never waits
(CLAUDE.md: no unbounded wait on an optional subsystem). Derived and
re-creatable: a file that cannot be written is built again next time.
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Iterable

#: records of a part -> {uid: JSON-able value}
Make = Callable[[Iterable[dict[str, Any]]], dict[str, Any]]


class PartCache:
    def __init__(self, kind: str, version: int, *, decode: Callable[[Any], Any] = lambda v: v,
                 max_parts: int = 256) -> None:
        self.kind, self.version, self.decode, self.max_parts = kind, version, decode, max_parts
        self._parts: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        self._lock = threading.Lock()
        self.queue: "queue.Queue[tuple[Path, Path, Any, Make]]" = queue.Queue(maxsize=1024)
        self._queued: set[str] = set()
        self._builder: threading.Thread | None = None

    def store(self, tree: Path) -> Path:
        """The kind's directory for a collection's SHARD tree: on the fast
        drive when one is named, keyed on the node's PART STORE the tree names
        its parts in (B1, app/hold/part_store.py) — one directory for every
        sister on that filesystem, so a part two sisters hold is read once
        (W5, docs/notes/sisters-share-the-work.md; a file is named by the
        part's root, its content address, so two parts never meet in one
        name); else `<name>/state/<kind>` beside it, as before."""
        from app.hold import part_store
        from app.store import derived
        return derived.place(self.kind, part_store.store_of(tree)) or (Path(tree).parent / "state" / self.kind)

    def shared(self) -> bool:
        """Its directory is the sisters' one (`store`): a fast drive is named."""
        from app.store import derived
        return derived.root(self.kind) is not None

    def _own(self, tree: Path) -> Path | None:
        """Where the kind's files were kept before they were shared: keyed on
        the tree itself (`derived.place(kind, tree)`), read on a miss so a
        file built then is not built again (RULE 1)."""
        from app.store import derived
        return derived.place(self.kind, tree)

    def file(self, store: Path, shard) -> Path:
        where = re.sub(r"[^\w.=-]", "_", f"{shard.slice}-{shard.n:05d}")
        return Path(store) / f"v{self.version}-{where}-{str(shard.root).split(':')[-1]}.json"

    def clear(self) -> None:
        with self._lock:
            self._parts.clear()

    def get(self, tree: Path, store: Path, shard, make: Make) -> dict[str, Any] | None:
        """{uid: decoded value} of the part, or None while it has no file —
        and then the part is queued for `build`."""
        path = self.file(store, shard)
        key = str(path)
        with self._lock:
            hit = self._parts.get(key)
            if hit is not None:
                self._parts.move_to_end(key)
                return hit
        try:
            raw = path.read_bytes()
        except OSError:
            raw = self._carry(tree, path, shard)
        try:
            if raw is None:
                raise OSError("no file")
            got = {u: self.decode(v) for u, v in json.loads(raw).items()}
        except (OSError, ValueError, TypeError, IndexError, KeyError, AttributeError):
            self._enqueue(tree, store, shard, make)
            return None
        with self._lock:
            self._parts[key] = got
            while len(self._parts) > self.max_parts:
                self._parts.popitem(last=False)
        return got

    def _carry(self, tree: Path, path: Path, shard) -> bytes | None:
        """The part's file where the tree's own directory kept it (`_own`),
        copied to the shared one (`path`); None where there is none."""
        own = self._own(tree)
        if own is None or own == path.parent:
            return None
        try:
            raw = (own / path.name).read_bytes()
        except OSError:
            return None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, path)
        except OSError:
            pass                        # derived: read from its old place again next time
        return raw

    def build(self, tree: Path, store: Path, shard, make: Make) -> Path | None:
        """Write the part's file: the part read through once, record by
        record, into a sibling renamed whole (invariant 2). None when the
        part cannot be read — nothing is written."""
        from app.hold import shard as shard_mod
        from app.pack import records as pack_records
        path = self.file(store, shard)
        if path.exists() or self._carry(tree, path, shard) is not None:
            return path
        part = Path(tree) / shard_mod.shard_path(shard.slice, shard.n)
        # THE FILE IS NAMED BY THE PART'S ROOT, so it is made only from bytes
        # of that root (CLAUDE.md: content, never a name or a stat): a part a
        # build re-issued at the path since the snapshot is not that part
        if not self._is_the_part(part, str(shard.root)):
            return None
        try:
            got = make(pack_records.iter_records(part))
        except (OSError, ValueError, KeyError):
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(json.dumps(dict(sorted(got.items()))).encode("utf-8"))
        os.replace(tmp, path)
        return path

    @staticmethod
    def _is_the_part(part: Path, root: str) -> bool:
        """`part` holds the bytes of `root`: by its stored name where it links
        into the node's store (named by its content, B1), else by hashing it
        (the build reads it whole anyway)."""
        from app.hold import part_store, shard as shard_mod
        try:
            held = part_store.stored_target(part)
            got = part_store.root_of_stored(held) if held is not None else shard_mod.pieces_root_of(part)
        except OSError:
            return False
        return got == root

    def _enqueue(self, tree: Path, store: Path, shard, make: Make) -> None:
        key = str(self.file(store, shard))
        with self._lock:
            if key in self._queued:
                return
            try:
                self.queue.put_nowait((Path(tree), Path(store), shard, make))
            except queue.Full:
                return                  # met again later; never waited for
            self._queued.add(key)
            if self._builder is None or not self._builder.is_alive():
                self._builder = threading.Thread(target=self._loop, name=self.kind, daemon=True)
                self._builder.start()

    def _loop(self) -> None:
        while True:
            try:
                tree, store, shard, make = self.queue.get(timeout=30)
            except queue.Empty:
                with self._lock:        # an enqueue under the lock sees this thread gone
                    if self.queue.empty():
                        self._builder = None
                        return
                continue
            try:
                self.build(tree, store, shard, make)
            except Exception:   # noqa: BLE001 — a part that cannot be built: per-record work, as before
                pass
            finally:
                with self._lock:
                    self._queued.discard(str(self.file(store, shard)))
                self.queue.task_done()
