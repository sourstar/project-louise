"""THE HELD INDEX — where each held record's line is, without SQLite.

A records build that reuses the lines of a held snapshot (`HeldRecords`,
app/pack/build.py) needs, for each uid, the part, frame and line that hold
it. The parts' own trailing indexes say it part by part; this module joins
them into one lookup the parse pool's children read.

WHY NOT SQLITE (operator, 2026-12-09: "Fuck the sqlite cache, the gap is
too wide"). It was one uid-keyed table: each part's uids landed all over
its B-tree, and wikidata's 2026-11 update (76.4 M records, 4,009 parts)
held ssd3 at 2.3 K reads/s and 2.6 K writes/s for ~22 min. Measured on one
machine at 11.4 M rows: the table 215 s and 88 GB written; the same table
filled a bucket at a time (main 6d1914c) 78 s and 4.3 GB; these sorted
arrays 15 s and 0.2 GB, 20,000 lookups in 32 ms.

THE FORM: a key per uid, FNV-1a 64 of its UTF-8 bytes (the named hash;
computed column by column with numpy, so a part's uids hash in one pass),
and two flat files sorted by key — `index.key` (uint64) and `index.val`
(part, frame, line as int32) — that a reader maps and binary-searches
(`numpy.searchsorted`, the standard sorted-static-table lookup: an SSTable
without its blocks). Two uids may share a key: every entry of a key is
returned, the last part first, and the caller takes the line whose `uid`
is the one it asked for (app/pack/build.py `held_or_parsed`), so a
collision costs a read, never a wrong record.

THE BUILD is an external sort by radix: (1) each part's entries are
appended to the bucket file of their key's top bits, committed every
COMMIT_S seconds (the bucket files fsynced, then `progress.json` replaced
atomically; a resume truncates each bucket file to its committed size and
takes the next part); (2) each bucket is sorted in memory (key, then part
descending) and appended to `index.key`/`index.val`, committed per bucket,
the bucket file then removed. Every unit is a few parts or one bucket:
bounded, resumable, a stop honoured between them (invariant 2). The
standard alternative, a store with a sorted bulk load (LMDB's MDB_APPEND,
RocksDB's SST ingestion), is a new dependency for one lookup; it would pay
if more than this one table needed it."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

#: what this module writes; a directory with another layout is built again
LAYOUT = 3
#: entries a bucket holds, about: its sort is in memory (20 bytes an entry)
BUCKET_ROWS = 2_000_000
BUCKETS_MAX = 1024
#: a commit at most this often while the parts are appended
COMMIT_S = 2.0

KEY = np.dtype("<u8")
VAL = np.dtype([("k", "<i4"), ("frame", "<i4"), ("line", "<i4")])
_ENTRY = np.dtype([("key", "<u8"), ("k", "<i4"), ("frame", "<i4"), ("line", "<i4")])

_FNV_OFFSET = np.uint64(0xCBF29CE484222325)
_FNV_PRIME = np.uint64(0x100000001B3)


def keys_of(uids: Sequence[str]) -> np.ndarray:
    """FNV-1a 64 of each uid's UTF-8 bytes, one numpy pass per byte column."""
    raw = [u.encode("utf-8") for u in uids]
    n = len(raw)
    h = np.full(n, _FNV_OFFSET, dtype=KEY)
    if not n:
        return h
    lens = np.fromiter((len(b) for b in raw), dtype=np.int64, count=n)
    width = int(lens.max())
    if width == 0:
        return h
    cols = np.frombuffer(b"".join(b.ljust(width, b"\0") for b in raw), dtype=np.uint8).reshape(n, width)
    with np.errstate(over="ignore"):
        for j in range(width):
            live = lens > j
            if not live.any():
                break
            h[live] = (h[live] ^ cols[live, j].astype(KEY)) * _FNV_PRIME
    return h


def buckets_for(total: int) -> int:
    """A power of two, so a key's bucket is its top bits."""
    want = max(1, min(BUCKETS_MAX, -(-int(total) // BUCKET_ROWS)))
    return 1 << (want - 1).bit_length()


def _bucket_of(keys: np.ndarray, buckets: int) -> np.ndarray:
    if buckets == 1:
        return np.zeros(len(keys), dtype=np.int64)
    return (keys >> np.uint64(64 - (buckets.bit_length() - 1))).astype(np.int64)


def _write_json(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _fsync(paths: Sequence[Path]) -> None:
    for p in paths:
        fd = os.open(p, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def build(index_dir: Path, paths: Sequence[str], parts_from: Callable[[int], Iterator[dict]],
          total: int, log: Callable[[str], None], stop=None) -> bool:
    """The held index of `paths` at `index_dir`. `parts_from(k)` yields the
    {uid: (frame, line)} of parts k, k+1, … in order (the caller reads
    ahead). `total` sizes the buckets (the build's planned count). False when
    `stop` was set: what was committed stays and the next call resumes."""
    index_dir = Path(index_dir)
    progress_path = index_dir / "progress.json"
    try:
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        same = json.loads((index_dir / "paths.json").read_text(encoding="utf-8")) == list(paths)
    except (OSError, ValueError):
        progress, same = {}, False
    if progress.get("layout") != LAYOUT or not same:
        shutil.rmtree(index_dir, ignore_errors=True)
        (index_dir / "in").mkdir(parents=True)
        (index_dir / "paths.json").write_text(json.dumps(list(paths)), encoding="utf-8")
        buckets = buckets_for(total)
        progress = {"layout": LAYOUT, "buckets": buckets, "parts": 0, "sizes": [0] * buckets,
                    "copied": 0, "key_size": 0, "val_size": 0, "done": False}
        _write_json(progress_path, progress)
    if progress["done"]:
        return True

    def stopped() -> bool:
        return stop is not None and stop.is_set()

    buckets = int(progress["buckets"])
    files = [index_dir / "in" / f"{b:04d}.bin" for b in range(buckets)]
    if int(progress["parts"]) < len(paths):
        for f, size in zip(files, progress["sizes"]):
            with open(f, "ab") as fh:      # a resume drops what was not committed
                fh.truncate(size)
        with contextlib.ExitStack() as stack:
            handles = [stack.enter_context(open(f, "ab")) for f in files]
            it = parts_from(int(progress["parts"]))
            stack.callback(getattr(it, "close", lambda: None))
            last = time.monotonic()
            for k in range(int(progress["parts"]), len(paths)):
                if stopped():
                    break
                _append(handles, next(it), k, buckets)
                progress["parts"] = k + 1
                if time.monotonic() - last >= COMMIT_S:
                    _commit_parts(handles, files, progress, progress_path)
                    last = time.monotonic()
            _commit_parts(handles, files, progress, progress_path)
        if int(progress["parts"]) < len(paths):
            return False
    key_path, val_path = index_dir / "index.key", index_dir / "index.val"
    for p, size in ((key_path, progress["key_size"]), (val_path, progress["val_size"])):
        with open(p, "ab") as fh:
            fh.truncate(size)
    for b in range(int(progress["copied"]), buckets):
        if stopped():
            return False
        entries = np.fromfile(files[b], dtype=_ENTRY) if files[b].exists() else np.empty(0, _ENTRY)
        # the key, then the LAST part first: the line a reader takes first
        entries = entries[np.lexsort((-entries["k"].astype(np.int64), entries["key"]))]
        vals = np.empty(len(entries), dtype=VAL)
        vals["k"], vals["frame"], vals["line"] = entries["k"], entries["frame"], entries["line"]
        with open(key_path, "ab") as fk, open(val_path, "ab") as fv:
            fk.write(np.ascontiguousarray(entries["key"]).tobytes())
            fv.write(vals.tobytes())
        _fsync([key_path, val_path])
        progress.update(copied=b + 1, key_size=key_path.stat().st_size, val_size=val_path.stat().st_size)
        _write_json(progress_path, progress)
        files[b].unlink(missing_ok=True)
    progress["done"] = True
    _write_json(progress_path, progress)
    shutil.rmtree(index_dir / "in", ignore_errors=True)
    log(f"[pack build] the records of {len(paths)} held part(s) indexed for reuse "
        f"({progress['key_size'] // KEY.itemsize} entries, {buckets} bucket(s))")
    return True


def _append(handles, uids: dict, k: int, buckets: int) -> None:
    """Part k's entries, each to its bucket's file."""
    if not uids:
        return
    names = list(uids)
    fl = np.array([uids[u] for u in names], dtype=np.int32).reshape(-1, 2)
    entries = np.empty(len(names), dtype=_ENTRY)
    entries["key"], entries["k"] = keys_of(names), k
    entries["frame"], entries["line"] = fl[:, 0], fl[:, 1]
    b_of = _bucket_of(entries["key"], buckets)
    order = np.argsort(b_of, kind="stable")
    entries, b_of = entries[order], b_of[order]
    cuts = np.searchsorted(b_of, np.arange(buckets + 1))
    for b in range(buckets):
        if cuts[b + 1] > cuts[b]:
            handles[b].write(entries[cuts[b]:cuts[b + 1]].tobytes())


def _commit_parts(handles, files, progress: dict, progress_path: Path) -> None:
    for h in handles:
        h.flush()
    _fsync(files)
    progress["sizes"] = [f.stat().st_size for f in files]
    _write_json(progress_path, progress)


@dataclass(frozen=True)
class _Open:
    stat: tuple[int, int, int, int]
    keys: np.ndarray
    vals: np.ndarray
    paths: list[str]


#: this process's maps, by index directory; reopened when index.key's full
#: stat moves (a stale hit is harmless: every line read is checked by uid)
_open_maps: dict[str, _Open] = {}


def _map(path: Path, dtype: np.dtype) -> np.ndarray:
    if path.stat().st_size == 0:
        return np.empty(0, dtype=dtype)
    return np.memmap(path, dtype=dtype, mode="r")


def _opened(index_dir: str) -> _Open:
    d = Path(index_dir)
    st = (d / "index.key").stat()
    stat = (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    got = _open_maps.get(index_dir)
    if got is None or got.stat != stat:
        progress = json.loads((d / "progress.json").read_text(encoding="utf-8"))
        if not progress.get("done") or progress.get("layout") != LAYOUT:
            raise FileNotFoundError(f"{d}: the held index is not built")
        got = _Open(stat, _map(d / "index.key", KEY), _map(d / "index.val", VAL),
                    json.loads((d / "paths.json").read_text(encoding="utf-8")))
        _open_maps[index_dir] = got
    return got


def lookup(index_dir: str, uids: Sequence[str]) -> dict[str, list[tuple[str, int, int]]]:
    """{uid: [(part path, frame, line), …]} for the `uids` the index has a
    key for, the last part first. A key two uids share returns both entries:
    the caller checks the line's `uid`."""
    ix = _opened(index_dir)
    if not uids or not len(ix.keys):
        return {}
    want = keys_of(uids)
    order = np.argsort(want, kind="stable")    # in key order: each search starts near the last
    lo = np.empty(len(want), dtype=np.int64)
    hi = np.empty(len(want), dtype=np.int64)
    lo[order] = np.searchsorted(ix.keys, want[order], side="left")
    hi[order] = np.searchsorted(ix.keys, want[order], side="right")
    n = hi - lo
    out: dict[str, list[tuple[str, int, int]]] = {}
    # one entry under the key, nearly every uid: gathered in one read
    one = np.flatnonzero(n == 1)
    if len(one):
        v = ix.vals[lo[one]]
        for i, k, frame, line in zip(one.tolist(), v["k"].tolist(), v["frame"].tolist(), v["line"].tolist()):
            out[uids[i]] = [(ix.paths[k], frame, line)]
    # several: a uid held by several parts, or a key two uids share
    for i in np.flatnonzero(n > 1).tolist():
        v = ix.vals[int(lo[i]):int(hi[i])]
        out[uids[i]] = [(ix.paths[k], frame, line)
                        for k, frame, line in zip(v["k"].tolist(), v["frame"].tolist(), v["line"].tolist())]
    return out
