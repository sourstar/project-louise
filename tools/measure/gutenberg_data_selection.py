"""gutenberg-data's selection, counted on the node's own gutenberg
(app/ask/gutenberg_data.py): how many books the rule reads and leaves out, by
the rule's reason and by language. Read only — it opens the current
snapshot's record parts held, and writes nothing.

Run against the counts München took on 2026-11-08
(docs/notes/wiki-gutenberg-amendments.md, "Which books": 3,752 IN by subject,
35,233 OUT, 40,727 the rest, over every language), before gutenberg-data's
first claim: a large difference means the rule as written and the rule as
counted differ, and the note says which.

    python -m tools.measure.gutenberg_data_selection gutenberg [--root <LOUISE_ROOT>]
"""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path


def _kind(why: str) -> str:
    """The reason's class, without the book's own heading."""
    return why.split(" '")[0].split(' "')[0].split(" (")[0]


def count(root: Path, name: str) -> dict:
    from app.ask import gutenberg_data
    from app.hold import collection as col
    from app.pack import records as pack_records
    from app.share import seeder
    shard_tree = col.shard_dir_of(root, name)
    snap = seeder.current_snapshot(shard_tree)
    if snap is None:
        raise SystemExit(f"{name}: no current snapshot under {shard_tree}")
    by_why: collections.Counter = collections.Counter()
    by_lang: collections.Counter = collections.Counter()
    selected = total = 0
    for s in snap.shards:
        part = Path(shard_tree) / s.path
        if not part.is_file():
            continue
        for rec in pack_records.iter_fields(part, ("lang", "subjects", "extra")):
            total += 1
            v = gutenberg_data.select(rec)
            by_why[(v.selected, _kind(v.why))] += 1
            if v.selected:
                selected += 1
                by_lang[str(rec.get("lang"))] += 1
    return {"collection": name, "snapshot": snap.snapshot_id, "records": total, "selected": selected,
            "rule_version": gutenberg_data.RULE_VERSION,
            "by_reason": [{"selected": k[0], "why": k[1], "books": n} for k, n in by_why.most_common()],
            "selected_by_language": dict(by_lang.most_common())}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("collection")
    # the CLI's own root (`node_create._default_root`: <LOUISE_ROOT>/collections), never a
    # path of our own: on the node it is /data/collections (München, 2026-12-01)
    p.add_argument("--root", type=Path, default=None)
    a = p.parse_args(argv)
    from app.node.node_create import _default_root
    print(json.dumps(count(a.root or _default_root(), a.collection), indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
