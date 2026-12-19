#!/usr/bin/env python3
"""deploy/16f/flatten_mounts.py — one mount per kind, a folder per collection
(operator, 2026-10-12), in the louise-rag app.

In every service that has them: every bind mount whose CONTAINER path is a
collection's `origin` or `shard` (or something mounted inside one, as
wikivec's `origin/data`) leaves; `/corpora`, `/shards` and the custom
origins named below come in; and `SHARDS_ROOT` / `ORIGINS_ROOT` are set, so
`create` links a new collection's folders there (app/hold/collection.py).
The per-collection paths themselves become symlinks on the host, made by the
runbook before this runs, so the paths every manifest stores do not move.

Run on the node with the app STOPPED, through TrueNAS's API client in this
process (set_platform_image.py's reasons: the config carries the admin token,
so it never reaches a command line, a log or this output). Prints the mounts
it removes and adds and the two variables, nothing else. Idempotent.
"""
from __future__ import annotations

import re
import sys

APP = "louise-rag"
#: a collection's origin or shard, or anything mounted inside one
PER_COLLECTION = re.compile(r"^/data/collections/[^/]+/(origin|shard)(/.*)?$")
#: (host, container, read-only in `web`)
SHARED = (("/mnt/tank/louise-corpora", "/corpora", True),
          ("/mnt/tank/apps/louise-shard", "/shards", False),
          ("/mnt/tank/media/public/books/project_gutenberg", "/corpora-custom/gutenberg", True),
          # the bundles (09 §9.7): a second copy of the vectors, on tank with
          # the SHARDs (operator, 2026-10-19); the web never reads them
          ("/mnt/tank/apps/louise-bundles", "/bundles", True))
ENV = {"SHARDS_ROOT": "/shards", "ORIGINS_ROOT": "/corpora", "BUNDLES_ROOT": "/bundles"}
SERVICES = ("web", "worker")

#: THE BUILD AREA (operator, 2026-11-07, docs/notes/storage-tiering.md §8:
#: "B, ssd3 as the build area"): a dataset on ssd3 mounted at /build in web
#: and worker, LOUISE_BUILD_DIR=/build (app/store/vector_place.py). Read and
#: written by both, as /data is: a table built there is searched from there
#: until it moves. The dataset's NAME IS MÜNCHEN'S TO REPORT: until it is
#: written here (or given as LOUISE_BUILD_HOST to the deploy), `build_area`
#: sees no dataset and the setting stays unset — nothing mounted, nothing set.
#: München created it 2026-11-07: ssd3/louise-build (atime off, lz4,
#: recordsize 1M, primarycache metadata), 7.14 TiB free.
BUILD_HOST: str | None = "/mnt/ssd3/louise-build"
BUILD_TARGET = "/build"

#: THE LANCE ROOT (operator, 2026-11-22: "Ssd4 is for lancedb only"; 2026-11-23:
#: "A", then "B", storage-tiering.md §12): the searched vector tables, in this
#: folder of the ssd4 dataset, bound at /data/lance in web and worker with
#: LOUISE_LANCE_ROOT=/data/lance (app/store/vector_place.py), while /data itself is
#: ssd3/louise-data since 2026-11-23 04:57Z (München). The deploy owns the bind:
#: lost, /data/lance would still be a directory — the empty mount point on
#: ssd3 — every collection refused and a new one's table made on ssd3.
LANCE_HOST: str | None = "/mnt/ssd4/apps/louise-rag/data/lance"
LANCE_TARGET = "/data/lance"


def lance_root(host: str | None = None, *, isdir=None) -> tuple[tuple, dict]:
    """`(shared, env)` for `apply`: the Lance root's bind and its variable
    when `host` (else LANCE_HOST) is a directory on this host, else nothing
    (a node without one: every table beside its collection, as before).
    `isdir` (tests): `os.path.isdir` by default."""
    import os
    host = host or LANCE_HOST
    if not host or not (isdir or os.path.isdir)(host):
        return (), {}
    return ((host, LANCE_TARGET, False),), {"LOUISE_LANCE_ROOT": LANCE_TARGET}


#: THE TWO CACHE AREAS (operator, 2026-11-14: "For very fast caching (like
#: embedding) use ssd5, for bulk caching use ssd3"; then "You need 2 caches, one
#: for fast mmap operations (like vectors caching) and one for things like files
#: caching (a decompressed corpus archive to be parsed)"; storage-tiering.md §10).
#: Each a dataset whose subfolders are mounted in web and worker:
#: - FAST (ssd5): `cache/` over `/data/cache`, the path LOUISE_CACHE_DIR already
#:   names — the kinds read at random or memory-mapped (app/store/derived.py);
#: - FILES (ssd3): `cache/` at `/data/files-cache`, LOUISE_FILES_CACHE_DIR — the
#:   FILES kinds, decompressed archives a parse streams through — and
#:   `pubmed-pack/` over `/data/pubmed-pack`, PUBMED_PACK_DIR's path.
#: No path a cache already has changes: derived.py keys a cache on its origin's
#: resolved path, and a kind moves between the two caches as the same
#: `<kind>/<tag>` bytes. The pubmed pack keeps its own path, never inside a
#: cache dir, where its files would share `pubmed-pack/`, a kind name of
#: derived.py's own tree, and `derived.held` (a rename's walk) would list each.
#: Each area is mounted only once its dataset holds READY, and never a
#: subfolder that is not there. The FAST area's READY comes after its copy is
#: compared (count, bytes, a sha256 sample) and it needs the FILES area beside
#: it: without it the packs would be built on ssd5. The FILES area needs no
#: copy: its packs are kept only upon need and built again by their readers
#: (operator 2026-11-14: "don't permanently use the solid state caching for
#: them, only upon need"; app/store/derived.py `evict_idle`).
#: The datasets' NAMES ARE MÜNCHEN'S TO REPORT (LOUISE_FAST_HOST and
#: LOUISE_FILES_HOST at the deploy override them). Reported 2026-11-14; neither
#: is mounted before its dataset holds READY.
FAST_HOST: str | None = "/mnt/ssd5/louise-fast-cache"
FILES_HOST: str | None = "/mnt/ssd3/louise-files-cache"
#: (subfolder of the dataset, container path, read-only in `web`)
FAST_MOUNTS = (("cache", "/data/cache", False),)              # web writes the speech cache
FILES_MOUNTS = (("cache", "/data/files-cache", True),
                ("pubmed-pack", "/data/pubmed-pack", True))
FILES_ENV = {"LOUISE_FILES_CACHE_DIR": "/data/files-cache"}
#: written by the operator's session in a dataset AFTER its copy is compared:
#: a half copy is never mounted over the whole
READY = "READY"
#: app/store/derived.py `FILES`, the kinds of the files cache (tests/test_deploy_
#: flatten_mounts.py holds the two equal): this runs on the host, without the app
FILES_KINDS = frozenset({"pubmed-pack", "legi-pack", "wikipedia-page-props", "wikidata-pack",
                         "neuris-snapshot", "origin-copy"})


def build_area(host: str | None = None, *, is_dataset=None) -> tuple[tuple, dict]:
    """`(shared, env)` for `apply`: the build area's mount and its variable
    when `host` (else BUILD_HOST) is a mounted dataset on this host, else
    nothing. `is_dataset` (tests): the check, `os.path.ismount` by default —
    a plain directory is not a dataset, and its properties are not the build
    area's (atime off, lz4, recordsize 1M, primarycache metadata)."""
    import os
    host = host or BUILD_HOST
    check = is_dataset or os.path.ismount
    if not host or not check(host):
        return (), {}
    return ((host, BUILD_TARGET, False),), {"LOUISE_BUILD_DIR": BUILD_TARGET}


def _area(host: str | None, mounts: tuple, check, there) -> tuple:
    if not host or not check(host) or not there(f"{host}/{READY}"):
        return ()
    return tuple((f"{host}/{sub}", target, ro) for sub, target, ro in mounts if there(f"{host}/{sub}"))


def data_host(cfg: dict) -> str | None:
    """The host folder behind the worker's `/data`: where the caches are
    today, before an area is mounted over or beside them."""
    for v in (cfg.get("services", {}).get("worker", {}) or {}).get("volumes") or []:
        src, dst = _parts(v)
        if dst == "/data":
            return src
    return None


#: THE GPU GOVERNOR'S STATE (storage-tiering.md §12, 2026-11-23): the governor
#: app binds the node's `state/` itself, `<the louise-rag app's /data>/state`.
#: Its file (deploy/truenas-gpu-governor.yaml) names the folder as it was when
#: written; the deploy applies it at every run, so the folder is taken from
#: the louise-rag app's own /data mount instead, wherever /data has moved — a
#: governor writing a stale copy of the node's state is never put back.
GOVERNOR_STATE = "/data/state"


def governor_config(want: dict, louise_cfg: dict) -> tuple[dict, list[str]]:
    """`want` (the governor app's file) with its `/data/state` bind taken from
    the louise-rag app's /data (`data_host`); `said`, the change if any.
    Refused (ValueError, nothing applied) when the app has no /data bind."""
    data = data_host(louise_cfg)
    if not data:
        raise ValueError("the louise-rag app's worker binds no /data: the governor's state is not placed")
    svc = (want.get("services") or {}).get("gpu-governor")
    if not isinstance(svc, dict) or not isinstance(svc.get("volumes"), list):
        raise ValueError("the governor's file has no gpu-governor volume list; not applied")
    said, vols = [], []
    for v in svc["volumes"]:
        src, dst = _parts(v)
        if dst == GOVERNOR_STATE:
            host = f"{data.rstrip('/')}/state"
            new = ({**v, "source": host} if isinstance(v, dict) else
                   ":".join([host, GOVERNOR_STATE, *v.split(":", 2)[2:]]))
            if new != v:
                said.append(f"gpu-governor: {src} -> {GOVERNOR_STATE} becomes {data.rstrip('/')}/state "
                            f"(the louise-rag app's /data)")
            vols.append(new)
        else:
            vols.append(v)
    if not any(_parts(v)[1] == GOVERNOR_STATE for v in vols):
        raise ValueError(f"the governor's file binds no {GOVERNOR_STATE}; not applied")
    svc["volumes"] = vols
    return want, said


def missing(area_cache: str, old_cache: str | None, *, files: bool, there, listdir, isdir) -> list[str]:
    """Every `<kind>/<tag>` the node's cache holds today (`old_cache`, on the
    host) of the kinds this area takes — the FILES kinds, or every other —
    that the area's copy (`area_cache`) lacks: a cache the copy missed would
    be REBUILT once the area is mounted (wikidata's pack, from the dump: days)."""
    if not old_cache or not there(old_cache):
        return []
    out = []
    for kind in sorted(listdir(old_cache)):
        if (kind in FILES_KINDS) != files or not isdir(f"{old_cache}/{kind}"):
            continue
        out += [f"{kind}/{tag}" for tag in sorted(listdir(f"{old_cache}/{kind}"))
                if not tag.startswith(".") and isdir(f"{old_cache}/{kind}/{tag}")
                and not there(f"{area_cache}/{kind}/{tag}")]
    return out


def cache_areas(fast_host: str | None = None, files_host: str | None = None, *, data: str | None = None,
                is_dataset=None, exists=None, listdir=None, isdir=None) -> tuple[tuple, dict, list[str]]:
    """`(shared, env, said)` for `apply`: the two cache areas' mounts and the
    files cache's variable, each area only when its host (else FAST_HOST,
    FILES_HOST) is a mounted dataset holding READY — the fast one only
    beside the files one, and only when its copy holds every cache of its
    kinds the node holds today under `<data>/cache` (the files area may
    start empty: its packs are built upon need); `said`, a line per area for the deploy's output. `is_dataset`,
    `exists`, `listdir`, `isdir` (tests): the `os` calls."""
    import os
    check, there = is_dataset or os.path.ismount, exists or os.path.exists
    ls, isd = listdir or os.listdir, isdir or os.path.isdir
    files = _area(files_host or FILES_HOST, FILES_MOUNTS, check, there)
    fast = _area(fast_host or FAST_HOST, FAST_MOUNTS, check, there)
    said = []
    old = f"{data}/cache" if data else None
    # the FILES area needs no copy: its packs are kept only upon need and
    # built again by their readers (operator 2026-11-14; app/store/derived.py
    # `evict_idle`) — it may start empty
    if fast:
        host = fast_host or FAST_HOST
        lacking = missing(f"{host}/cache", old, files=False, there=there, listdir=ls, isdir=isd)
        if lacking:
            said.append(f"fast cache: NOT mounted: its copy lacks {len(lacking)} of today's caches "
                        f"({', '.join(lacking[:5])}{' …' if len(lacking) > 5 else ''}), which would be rebuilt")
            fast = ()
    env = dict(FILES_ENV) if any(t == "/data/files-cache" for _, t, _ in files) else {}
    if not any(line.startswith("files cache:") for line in said):
        said.append("files cache: " + ", ".join(f"{h} -> {t}" for h, t, _ in files) if files else
                    "files cache: no ssd3 dataset named, mounted and READY: the packs stay where they are")
    if fast and not files:
        said.append("fast cache: NOT mounted: it needs the files cache beside it (the packs were not "
                    "copied to it and would be rebuilt)")
        fast = ()
    elif not any(line.startswith("fast cache:") for line in said):
        said.append("fast cache: " + ", ".join(f"{h} -> {t}" for h, t, _ in fast) if fast else
                    "fast cache: no ssd5 dataset named, mounted and READY: the caches stay where they are")
    return files + fast, env, said


def _parts(v) -> tuple[str | None, str | None]:
    if isinstance(v, str):
        bits = v.split(":")
        return (bits[0], bits[1] if len(bits) > 1 else None)
    if isinstance(v, dict):
        return (v.get("source"), v.get("target"))
    return (None, None)


def apply(cfg: dict, shared=SHARED, env=ENV) -> list[str]:
    services = cfg.get("services")
    if not isinstance(services, dict):
        raise ValueError("the app config has no services mapping; not touched")
    said: list[str] = []
    for name in SERVICES:
        svc = services.get(name)
        if not isinstance(svc, dict):
            continue
        vols = svc.get("volumes")
        if not isinstance(vols, list):
            raise ValueError(f"service {name} has no volume list; not touched")
        keep = []
        for v in vols:
            src, dst = _parts(v)
            if dst and PER_COLLECTION.match(dst):
                said.append(f"{name}: remove {src} -> {dst}")
            else:
                keep.append(v)
        targets = {_parts(v)[1] for v in keep}
        for host, target, ro_in_web in shared:
            if target not in targets:
                keep.append(f"{host}:{target}" + (":ro" if ro_in_web and name == "web" else ""))
                said.append(f"{name}: add {host} -> {target}" + (" (ro)" if ro_in_web and name == "web" else ""))
        svc["volumes"] = keep
        e = svc.setdefault("environment", {})
        if not isinstance(e, dict):
            raise ValueError(f"service {name}'s environment is not a mapping; not touched")
        for k, val in env.items():
            if e.get(k) != val:
                e[k] = val
                said.append(f"{name}: {k}={val}")
    return said


def main(argv: list[str]) -> int:
    from truenas_api_client import Client
    with Client() as c:
        cfg = c.call("app.store.config", APP)
        try:
            said = apply(cfg)
        except ValueError as e:
            print(f"flatten_mounts: {e}", file=sys.stderr)
            return 2
        for line in said:
            print(line)
        if not said:
            print("nothing to change")
            return 0
        try:
            c.call("app.update", APP, {"custom_compose_config": cfg}, job=True)
        except Exception as e:   # noqa: BLE001 — its message may quote the config: the type alone
            print(f"flatten_mounts: app.update failed ({type(e).__name__}); see /var/log/middlewared.log",
                  file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
