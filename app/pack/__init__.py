"""The pack — one distribution format for a collection's corpus, vectors,
index and proofs (docs/notes/pack-format.md).

    records.py      record shards: JSON Lines in independent zstd frames + index
    slicing.py      how a corpus is split into slices and shards (per plugin)
    manifest.py     the signed manifest
    build.py        the records build: a collection's documents -> record shards
    held_index.py   where each held record's line is, for a build that reuses them
    plate_cache.py  a document's plates read once by parse and build
    cutoff.py       which date a record carries for a dated snapshot (per plugin)
    verify.py       the deterministic local checks

The commands `pack build` and `pack verify` are retired (07 §7.6): the
build is `hold records build`, the checks are `hold check`.

The `packed` plugin, which served a pack as a corpus, and `pack adopt` are
retired (2026-09-14; removed from the tree 2026-11-01, attic/ at c572c3b).
"""
