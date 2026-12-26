"""Build a collection's place index now, and say what it took: its seconds,
its places and the largest process's peak memory (app/hold/place_index.py;
asked by München, 2026-12-26, to run it in a capped container before the
worker does).

    python -m tools.measure.place_index_build wikidata

It IS the index the worker would build, where the worker looks for it, so
the worker finds it there and builds nothing, and it answers at once, even
where platform.toml's `[node] build_place_index` is off. Stopped, it goes on from the
parts already read. A worker that starts meanwhile waits for this build (one
builder at a time, `derived.building`).
"""
from __future__ import annotations

import json
import sys

from app.engines import collections as collections_mod
from app.hold import collection as col, place_index
from app.share import seeder


def main(name: str) -> int:
    c = next((c for c in collections_mod.load_all() if c.name == name), None)
    if c is None:
        print(f"{name}: no collection of this name here")
        return 1
    tree = col.shard_dir_of(collections_mod.louise_root() / "collections", c.name)
    snap = seeder.cached_snapshot(tree)
    if snap is None or not place_index.of(c.plugin):
        print(f"{name}: no snapshot here, or its records do not say where they are")
        return 1
    dest = place_index.base(tree) / place_index.key_of(snap)
    parts = [(str(s.root), str(tree / s.path)) for s in snap.shards]
    print(f"{name}: {len(parts)} parts -> {dest}", flush=True)
    print(json.dumps(place_index.build_isolated(parts, c.plugin, dest)))
    place_index.answers(tree, dest.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
