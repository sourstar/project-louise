"""WHERE A COLLECTION'S RECORDS ARE, indexed for "what is around me"
(docs/notes/client-interfaces.md §9; operator, 2026-12-26: "use the GPS
position in questions"): the spatial index the guide in the car asked for
(docs/notes/wikidata-plugins.md, `search_nearby(position, radius)`).

A collection whose plugin gives `index_place(extra)` (wikidata: P625) gets
one SQLite file of the places its CURRENT snapshot holds: a point in an
R*Tree (SQLite's own module, the standard structure for this), its names,
how many sitelinks it has, and what it lies in. Read from the collection's
own records alone; what it answers is a look at ask time (app/ask/places.py).

Derived, never exchanged (invariant 6): under `LOUISE_CACHE_DIR`, beside the
collection's shard where no fast drive is named. KEYED ON THE CONTENT of the
snapshot's parts, so sisters holding the same records have ONE index, built
once (02 §2.7). A new snapshot's is built whole, then takes the old one's
place: until then the old one answers.

RESUMED, BOUNDED (München's review, 2026-12-26, before its first deploy):
each part's places are a file of their own under `parts/`, moved into place
when the part is read, so a stopped build loses the parts being read and no
other; and no process of the build may take more than `DATA_LIMIT`, by the
kernel (RLIMIT_DATA, which the pool's children inherit): past it the build
fails, said once — it never brings the container to its memory cap.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
import unicodedata
from pathlib import Path
from typing import Any

from app.store import derived

KIND = "place-index"
#: moves when what a place holds changes: every index is built again. 2: `called`, the places by name (2026-12-26)
VERSION = 2
FILE = "places.sqlite"
#: parts read at once: wikidata's frames are up to ~173 MB each, and one is held whole
READERS = 3
#: what each process of a build may allocate past what it starts with: READERS and the one that writes
DATA_LIMIT = 1 << 30
#: SQLite's page cache, KiB: while the places are written, and while their keys
#: are sorted. A sort takes twice its cache beside the pages held: at 256 MiB it
#: met DATA_LIMIT after every part was read (the node, 2026-12-26). 12 M keys,
#: measured: 536 MiB and 24 s at 256, 80 MiB and 16 s at 32
WRITE_KIB, SORT_KIB = 262_144, 32_768
_SCHEMA = """
CREATE TABLE places (id INTEGER PRIMARY KEY, key TEXT NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL,
                     links INTEGER NOT NULL, names TEXT NOT NULL, inside TEXT NOT NULL);
CREATE VIRTUAL TABLE around USING rtree(id, lat0, lat1, lon0, lon1);
CREATE TABLE called (name INTEGER NOT NULL, id INTEGER NOT NULL);
"""


def folded(name: str) -> str:
    """A name as it is looked up: no case, no accents, one space between words ("Saint-Rémi" is "saint remi")."""
    flat = "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", flat))


def name_key(name: str) -> int:
    """64 bits of a folded name: `called` holds these and not the words, a third
    of the bytes. The place's own names say whether it is meant."""
    return int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big", signed=True)


def of(plugin: str) -> bool:
    """Whether this plugin's records say where they are."""
    from app.engines import collections as collections_mod
    return callable(getattr(collections_mod.PLUGIN_REGISTRY.get(plugin), "index_place", None))


def key_of(snap) -> str:
    """The parts' own content addresses, and this index's version."""
    h = hashlib.blake2b(f"places/{VERSION}".encode(), digest_size=16)
    for root in sorted(str(s.root) for s in snap.shards):
        h.update(root.encode())
    return h.hexdigest()


def base(shard_tree: Path) -> Path:
    """Every collection's on the fast drive, so sisters meet there."""
    own = derived.place(KIND, Path(shard_tree))
    return own.parent if own is not None else Path(shard_tree).parent / f".{Path(shard_tree).name}.{KIND}"


def _pointer(shard_tree: Path) -> Path:
    return base(shard_tree) / f"{derived.tag(Path(shard_tree))}.now"


def held(shard_tree: Path) -> Path | None:
    """The index that answers for the collection of this shard now: its
    current snapshot's, or the one before while that is built. None: none yet."""
    try:
        p = base(shard_tree) / _pointer(shard_tree).read_text(encoding="utf-8").strip() / FILE
    except OSError:
        return None
    return p if p.is_file() else None


def answers(shard_tree: Path, key: str) -> None:
    """From now on the index `key` answers for this collection."""
    now = _pointer(shard_tree)
    if held(shard_tree) != now.parent / key / FILE:
        tmp = now.with_name(f".{now.name}.{os.getpid()}")
        tmp.write_text(key, encoding="utf-8")
        os.replace(tmp, now)


def index_part(path: str, plugin: str, out: str) -> int:
    """A task of `build`: the places of one part, a JSON line each, in the
    file `out`, which is there once it is whole. Gives this process's peak
    memory in bytes (0 where the kernel does not say)."""
    from app.engines import collections as collections_mod, pool_progress
    from app.pack import records as pack_records
    source = collections_mod.PLUGIN_REGISTRY[plugin]
    mark: bytes = source.PLACE_MARK
    p, dest = Path(path), Path(out)
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
    index = pack_records.read_index(p)
    with open(tmp, "w", encoding="utf-8") as f:
        for k in range(len(index.frames)):
            for raw in pack_records.read_frame(p, index, k):
                if mark not in raw:              # nine records in ten: never decoded
                    continue
                got = source.index_place(json.loads(raw).get("extra") or {})
                if got is not None:
                    f.write(json.dumps(got, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, dest)
    return pool_progress.peak_of_pid(os.getpid()) or 0


def _places(path: Path):
    with open(path, encoding="utf-8") as f:
        for line in f:
            key, lat, lon, links, names, inside = json.loads(line)
            yield key, lat, lon, links, json.dumps(names, ensure_ascii=False), json.dumps(inside)


def build(parts: list[tuple[str, str]], plugin: str, dest: Path, *, stop=None) -> dict[str, Any]:
    """The index of these parts, `(content address, file)` each, at `dest`, if
    it is not there yet: a part a task on the parse pool, those a stopped
    build read not read again; then one file of them all, moved into place
    whole. `stop()`, asked between parts, ends it with nothing published."""
    from app.engines import parallel, pool_progress
    dest = Path(dest)
    if (dest / FILE).is_file():
        return {"skipped": "built", "place": str(dest)}
    t0 = time.monotonic()
    with derived.building(dest):
        if (dest / FILE).is_file():
            return {"skipped": "built", "place": str(dest)}
        read = dest / "parts"
        read.mkdir(parents=True, exist_ok=True)
        files = {read / hashlib.blake2b(root.encode(), digest_size=16).hexdigest(): p for root, p in sorted(parts)}
        todo = [(p, plugin, str(f)) for f, p in files.items() if not f.is_file()]
        peak = 0
        results = parallel.each_part_unordered(index_part, todo, limit=READERS)
        for i, (_k, got) in enumerate(results, 1):
            peak = max(peak, got)
            if i < len(todo) and stop is not None and stop():
                results.close()
                return {"stopped": f"with {i} of {len(todo)} part(s) left read", "place": str(dest)}
        tmp = dest / f"{FILE}.tmp"
        tmp.unlink(missing_ok=True)              # a stopped build's
        con = sqlite3.connect(tmp)
        try:
            con.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + f"PRAGMA cache_size=-{WRITE_KIB};" + _SCHEMA)
            n = 0
            for f in files:
                if stop is not None and stop():
                    return {"stopped": "every part read, the index not written", "place": str(dest)}
                for n, r in enumerate(_places(f), n + 1):
                    con.execute("INSERT INTO places VALUES (?,?,?,?,?,?,?)", (n, *r))
                    con.execute("INSERT INTO around VALUES (?,?,?,?,?)", (n, r[1], r[1], r[2], r[2]))
                    con.executemany("INSERT INTO called VALUES (?,?)", [(name_key(k), n) for k in
                                    sorted({folded(x) for x in json.loads(r[4]).values()} - {""})])
            con.commit()
            con.execute(f"PRAGMA cache_size=-{SORT_KIB}")
            con.execute("CREATE INDEX places_key ON places(key)")
            con.commit()
            con.execute("CREATE INDEX called_name ON called(name, id)")
            con.commit()
        finally:
            con.close()
        with open(tmp, "rb") as f:
            os.fsync(f.fileno())
        out = {"places": n, "parts": len(files), "read_now": len(todo), "seconds": round(time.monotonic() - t0),
               "bytes": tmp.stat().st_size, "peak_mib": max(peak, pool_progress.peak_of_pid(os.getpid()) or 0) >> 20}
        (dest / "built.json").write_text(json.dumps(out), encoding="utf-8")
        os.replace(tmp, dest / FILE)
        shutil.rmtree(read, ignore_errors=True)
    return {**out, "place": str(dest)}


def bounded() -> None:
    """This process and those it starts: `DATA_LIMIT` each PAST WHAT IT HOLDS
    ALREADY, as the parse lane's and the claim index's. The kernel counts what
    is reserved: a child imports its parent's main module again, and the
    worker's, with its libraries' thread stacks and arenas, comes to 1.3 GB of
    which 160 MB are used. An absolute 1 GB left it no thread (the node,
    2026-12-26: "can't start new thread"). Those it starts import the same."""
    import resource
    from app.engines import parallel
    hard = resource.getrlimit(resource.RLIMIT_DATA)[1]
    want = (parallel._vm_data() or 0) + DATA_LIMIT
    if hard != resource.RLIM_INFINITY:
        want = min(want, hard)
    resource.setrlimit(resource.RLIMIT_DATA, (want, hard))


def _build_child(parts: list[tuple[str, str]], plugin: str, dest: str) -> None:
    """`build_isolated`'s process: the parent watched (a worker gone ends it),
    into the place the PARENT resolved."""
    from app.engines import parallel
    bounded()
    parallel.name_process(parallel.PLACES_COMM)
    parallel.watch_parent()
    build(parts, plugin, Path(dest))


def build_isolated(parts: list[tuple[str, str]], plugin: str, dest: Path, *, stop=None, poll_s: float = 1.0) -> dict[str, Any]:
    """`build` in a PROCESS OF ITS OWN, as a claim index's
    (`claim_index.build_isolated`, whose reasons are these): its memory lives
    and dies with it, and `stop()` ends it within a second."""
    import multiprocessing
    p = multiprocessing.get_context("spawn").Process(target=_build_child, args=(parts, plugin, str(dest)),
                                                     name="place-index-build", daemon=False)
    p.start()
    while p.exitcode is None:
        p.join(poll_s)
        if p.exitcode is None and stop is not None and stop():
            p.terminate()
            p.join(10)
            return {"stopped": "the worker stopped during the build", "place": str(dest)}
    if p.exitcode != 0 or not (dest / FILE).is_file():
        raise RuntimeError(f"the build's process exited {p.exitcode} and wrote no index")
    try:
        return {**json.loads((dest / "built.json").read_text(encoding="utf-8")), "place": str(dest)}
    except (OSError, ValueError):                # what it cost is lost, not the index
        return {"place": str(dest)}


def maintain(root: Path, snapshot_of, *, stop=None, log=print, failed: dict[str, str] | None = None,
             isolated: bool = False, building: bool = True) -> list[dict[str, Any]]:
    """The place index of every collection held under `root` that says where
    its records are, where its current snapshot (`snapshot_of(shard tree)`)
    has none; then the indexes no collection names are removed. Idempotent,
    one at a time, `stop()` asked between parts; a failed build is said once
    and left until the snapshot changes; under the collection's write lock,
    and left to the next pass where another writer has it (as
    `claim_index.maintain`). `building=False` builds none: those that are
    there are still taken into use, and the old ones removed."""
    from app.engines import collections as collections_mod
    from app.hold import claim_index, collection as col
    failed = {} if failed is None else failed
    out: list[dict[str, Any]] = []
    named: dict[Path, set[str]] = {}
    # EVERY COLLECTION HELD keeps the index it answers from, a shelved one too,
    # which `load_all` does not give: found again, it needs no new pass
    for folder in Path(root).iterdir() if Path(root).is_dir() else ():
        tree = folder / col.SHARD_DIR
        if (used := held(tree)) is not None:
            named.setdefault(base(tree), set()).update((used.parent.name, _pointer(tree).name))
    whole = True                                 # every collection's index is its current snapshot's
    for c in collections_mod.load_all():
        if stop is not None and stop():
            return out
        if not of(c.plugin):
            continue
        tree = col.shard_dir_of(Path(root), c.name)
        try:
            snap = snapshot_of(tree)
        except Exception:   # noqa: BLE001 — an unreadable snapshot is its own check's to name
            snap = None
        if snap is None:
            whole = False
            continue
        dest = base(tree) / key_of(snap)
        named.setdefault(dest.parent, set()).update((dest.name, _pointer(tree).name))
        if (dest / FILE).is_file():              # built, or a sister's: the same records
            answers(tree, dest.name)
            continue
        whole = False
        if not building or str(dest) in failed:
            continue
        parts = [(str(s.root), str(tree / s.path)) for s in snap.shards if (tree / s.path).is_file()]
        if len(parts) < len(snap.shards):        # still coming: an index of half of it would be kept as whole
            continue
        try:
            got = claim_index._under_its_lock(root, c.name, lambda: (
                build_isolated(parts, c.plugin, dest, stop=stop) if isolated else build(parts, c.plugin, dest, stop=stop)))
        except claim_index._NotNow:
            continue
        except Exception as e:   # noqa: BLE001 — said once; the snapshot's next version is tried
            failed[str(dest)] = f"{type(e).__name__}: {e}"
            log(f"[places] {c.name}: the place index of {snap.snapshot_id} could not be built ({failed[str(dest)]}); "
                f"a position is answered without it")
            continue
        if "stopped" in got:
            return out
        answers(tree, dest.name)
        log(f"[places] {c.name}: place index of {snap.snapshot_id} built "
            f"({got.get('places')} places in {got.get('seconds')} s, {(got.get('bytes') or 0) >> 20} MiB, {got.get('peak_mib')} MiB at most in one process): "
            f"a position is answered with what is around it")
        out.append({"collection": c.name, **got})
    if whole:
        for parent, names in named.items():
            for old in parent.iterdir():
                if old.name in names or old.name.startswith("."):
                    continue
                shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
    return out
