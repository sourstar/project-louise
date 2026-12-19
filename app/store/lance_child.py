"""The Lance calls that leave index files open, each run in a child process
that ends with it (München, 2026-11-12).

MEASURED. The worker's fd census, two readings on one process six hours
apart: index files open 6 -> 52, and 38 of them deleted, every one
`chunks.lance/_indices/<uuid>/{index,auxiliary}.idx` of normattiva-nemo:
4,499 MiB of deleted bytes pinned on ssd3 until the worker restarts, more at
every refresh. Reproduced with lance 9.0.1 (tests/test_lance_child.py):
`optimize_indices` (a delta, and a merge of deltas) and `compact_files`
keep open, for the life of the process, the vector-index files they read,
through the worker's shared Session OR a fresh one, the dataset dropped and
collected. The prune then deletes the files merged away, and the process
pins them. The scalar (BTREE) refresh does not.

THE STANDARD: a native resource a library does not give back is released by
ending the process that holds it: process-per-task isolation, what
`multiprocessing.Pool(maxtasksperchild=…)` exists for ("to enable unused
resources to be freed"). Each call is ONE task in a single-use child,
SPAWNED and never forked (the worker holds threads and SQLite connections,
app/engines/parallel.py), watching its parent (`parallel.watch_parent`); it reopens
the dataset by its URI, makes the one commit, and exits. The commit is
Lance's own, atomic as before; the caller waits for it as it waited for the
call in-process, and re-reads the table after it (the callers' `forget`).
The cost: a process start and an import of lance, ~1-2 s, beside a refresh
of seconds to minutes. Upstream: no issue found for this on 2026-11-12. When
Lance closes these readers, LANCE_CHILD=0 is the same behaviour without the
child.

A child that cannot be started (EMFILE, EAGAIN: the exhaustion this guards
against) runs the call here, so the work is done and the leak taken. A child
the kernel kills raises `ChildLost`: the caller defers (the worker's
maintenance logs "deferred" and asks again on its next beat), and the table
is as the last commit left it.
"""
from __future__ import annotations

import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from types import SimpleNamespace
from typing import Any

from . import config

#: what `compact_files`' metrics say, carried back from the child
METRICS = ("fragments_removed", "fragments_added", "files_removed", "files_added")


class ChildLost(RuntimeError):
    """The child running a Lance call died before it answered (an OOM, a
    SIGKILL): a deferral, never the caller's data."""


def _run(op: str, uri: str, kw: dict[str, Any], caches: tuple[int, int]) -> dict[str, Any]:
    """In the child: the one call, on the dataset as it is now, its caches
    bounded as the worker's are (`caches`: index, metadata). Without them a
    dataset takes Lance's defaults (6 GiB of index, 1 GiB of metadata), the
    unbounded state the worker's Session was made to end (2026-11-08: 16.8
    GB anon RSS, OOM-killed), in the worker's cgroup, where an OOM kills the
    largest process: the worker (München's review, 2026-11-12)."""
    import lance
    index, metadata = caches
    ds = lance.dataset(uri, index_cache_size_bytes=index, metadata_cache_size_bytes=metadata)
    if op == "optimize_indices":
        ds.optimize.optimize_indices(**kw)
        return {}
    if op == "compact_files":
        m = ds.optimize.compact_files(**kw)
        return {k: getattr(m, k, None) for k in METRICS}
    if op == "segments":
        return _segments(ds, kw["name"])
    raise ValueError(f"no such Lance call here: {op}")


def _segments(ds, name: str) -> dict[str, Any]:
    """An index's segments as Lance counts them: the rows each holds, the
    base first, and each one's partitions. Read without the centroids (a
    4096-partition, 2048-dim segment carries 33 MB of them; Lance's coming
    default, said by its own warning)."""
    import os
    os.environ.setdefault("LANCE_INCLUDE_VECTOR_CENTROIDS", "false")
    st = ds.stats.index_stats(name)
    return {"rows": [int(r) for r in st.get("num_indexed_rows_per_delta") or []],
            "partitions": [s.get("num_partitions") for s in st.get("indices") or []]}


def _here(op: str, ds, kw: dict[str, Any]):
    """The call in this process, on the caller's own dataset: what the code
    did before (LANCE_CHILD=0, or no child to be had)."""
    if op == "segments":
        return SimpleNamespace(**_segments(ds, kw["name"]))
    return getattr(ds.optimize, op)(**kw)


def _call(op: str, ds, kw: dict[str, Any]):
    if not config.LANCE_CHILD:
        return _here(op, ds, kw)
    from ..engines import embeddings, parallel
    uri = str(ds.uri)
    caches = embeddings._budget(config.WORKER_LANCE_CACHE_BYTES)
    try:
        ex = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                                 initializer=parallel.lance_child_init)
    except OSError:
        return _here(op, ds, kw)                # no child to be had: here, leak and all
    try:
        try:
            fut = ex.submit(_run, op, uri, kw, caches)
        except (OSError, BrokenProcessPool):
            return _here(op, ds, kw)            # the child could not start
        try:
            return SimpleNamespace(**fut.result())
        except BrokenProcessPool as e:
            raise ChildLost(f"the process running Lance's {op} on {uri} died before it "
                            f"answered; asked again later") from e
    finally:
        ex.shutdown(wait=True, cancel_futures=True)


def _peak_rss_bytes() -> int:
    """This process's peak resident memory (Linux reports kilobytes): its own
    pages, never the file cache its reads went through."""
    import resource
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024


def _index_config(kind: str, options: dict[str, Any]):
    from lancedb.index import IvfFlat, IvfPq
    return (IvfFlat if kind == "ivf_flat" else IvfPq)(**options)


def _build(uri: str, column: str, kind: str, options: dict[str, Any], caches: tuple[int, int]) -> dict[str, Any]:
    """In the child: the table reopened through LanceDB by its directory and
    name (`<db>/<name>.lance`), its caches bounded as the worker's, and the
    index built as `tbl.create_index` builds it in the worker — the same
    call, the same configuration. Its peak memory is the build's own."""
    import time
    from pathlib import Path

    import lancedb
    index, metadata = caches
    path = Path(uri)
    db = lancedb.connect(str(path.parent), session=lancedb.Session(
        index_cache_size_bytes=index, metadata_cache_size_bytes=metadata))
    tbl = db.open_table(path.name[:-len(".lance")] if path.name.endswith(".lance") else path.name)
    t0 = time.monotonic()
    tbl.create_index(column, config=_index_config(kind, options), replace=True)
    return {"seconds": time.monotonic() - t0, "peak_rss_bytes": _peak_rss_bytes()}


def create_index(tbl, column: str, kind: str, options: dict[str, Any]):
    """A VECTOR INDEX BUILT IN A SINGLE-USE CHILD (München, 2026-12-01:
    gutenberg's retrain in the worker, 10.5M rows of 2,560 dimensions,
    left the worker's cgroup at a 19.8 GB peak of its 24 GiB cap; the file
    cache it read through and the build's own memory cannot be told apart
    after the fact, and wikidata's, alone in a container, peaked at 3.17
    GB). In the child, the build's peak is its own (`peak_rss_bytes`), and
    a memory kill takes the child, the largest process in the cgroup, never
    the worker: it raises ChildLost. `options`: the IvfFlat/IvfPq keywords.
    Without a child (LANCE_CHILD=0, or none to be had) the build runs here,
    as before, its peak not known (None)."""
    import time
    ds = None
    try:
        ds = tbl.to_lance()
    except Exception:   # noqa: BLE001 — no pylance: no URI to reopen by
        ds = None

    def here():
        t0 = time.monotonic()
        tbl.create_index(column, config=_index_config(kind, options), replace=True)
        return SimpleNamespace(seconds=time.monotonic() - t0, peak_rss_bytes=None)
    if not config.LANCE_CHILD or ds is None:
        return here()
    from ..engines import embeddings, parallel
    uri = str(ds.uri)
    caches = embeddings._budget(config.WORKER_LANCE_CACHE_BYTES)
    try:
        ex = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                                 initializer=parallel.lance_child_init)
    except OSError:
        return here()
    try:
        try:
            fut = ex.submit(_build, uri, column, kind, options, caches)
        except (OSError, BrokenProcessPool):
            return here()
        try:
            return SimpleNamespace(**fut.result())
        except BrokenProcessPool as e:
            raise ChildLost(f"the process building the vector index of {uri} died before it "
                            f"answered (a memory kill, most likely)") from e
    finally:
        ex.shutdown(wait=True, cancel_futures=True)


def optimize_indices(ds, **kw) -> None:
    """`ds.optimize.optimize_indices(**kw)`, in a child that reopens the
    dataset by its URI and ends with the call."""
    _call("optimize_indices", ds, kw)


def compact_files(ds, **kw):
    """`ds.optimize.compact_files(**kw)`, in a child that reopens the dataset
    by its URI and ends with the call; its metrics (`METRICS`) as attributes."""
    return _call("compact_files", ds, kw)


def segments(ds, name: str):
    """The index `name`'s segments (`rows`, `partitions`: the base first),
    read in a child like the calls above: reading a segment opens its file."""
    return _call("segments", ds, {"name": name})
