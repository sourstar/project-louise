"""DIAGNOSTIC (read-only): what one document of the rdf stage costs, by
collection and by kind of unit (the operator, 2026-12-18: "Find out why the
Nemotron parse is four times slower" — wikipedia-nemo's rdf at 31.2 ms a
document against wikipedia's 8.3 in the scheduler's line).

  python tools/measure/rdf_cost.py wikipedia-nemo [--against wikipedia] [-n 2000] [--profile 25]
      [--save-uids FILE | --uids FILE] [--unpatched]

`--save-uids FILE` writes the sample's uids, one a line; `--uids FILE` takes
that list instead of the pending selection, so a before/after is over the
same documents. `--unpatched` parses with mwparserfromhell's own
`parse_anything` (app/plugins/wikipedia/mwp_imports.py `original()`), for
the before side of the import hoist.

Takes the first `-n` documents the rdf stage would select for the collection
(the worker's own `_RDF_PENDING` predicate, in its index order, read-only),
and parses each exactly as the stage does (`plugin_io.metadata` through the
collection's own `plugin_instance`, i.e. at the parser version its Codex
names). With `--against`, the SAME uids are parsed again through the other
collection's plugin instance, so the two costs are over one population.

One JSON object on stdout:
  * per collection: its Codex's parser version, the plugin class, ms/doc
    over all and per unit kind (`archive` parquet segment / `dump` stream),
    the distinct work spans (multistream chunks) the sample touches and its
    pages per span — a page alone in its chunk pays the chunk's whole bz2
    decompression and XML parse;
  * with `--profile N`: cProfile's top N functions by own time, per
    collection.
Nothing is written but `--save-uids`'s file; the stream cache is cleared between the two runs.
"""
from __future__ import annotations

import argparse
import contextlib
import cProfile
import io
import json
import pstats
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

PENDING = ("SELECT * FROM documents WHERE in_scope=1 AND rdf_done=0 AND error IS NULL "
           "AND retries<? LIMIT ?")
BY_UID = "SELECT * FROM documents WHERE uid=?"


def kind_of(row) -> str:
    from app.plugins.wikipedia import archive
    try:
        return "archive" if archive.is_archive_locator(str(row["path"] or "")) else "dump"
    except Exception:   # noqa: BLE001 — another plugin: one kind
        return "unit"


def pending_rows(collection, n: int, retries: int) -> list[dict]:
    from app.store import db
    con = db.read_only_connect(collection)
    if con is None:
        raise SystemExit(f"{collection.name}: no manifest")
    try:
        return [dict(r) for r in con.execute(PENDING, (retries, n)).fetchall()]
    finally:
        con.close()


def rows_by_uid(collection, uids: list[str]) -> list[dict]:
    from app.store import db
    con = db.read_only_connect(collection)
    if con is None:
        raise SystemExit(f"{collection.name}: no manifest")
    try:
        out = []
        for u in uids:
            r = con.execute(BY_UID, (u,)).fetchone()
            if r is not None:
                out.append(dict(r))
        return out
    finally:
        con.close()


def clear_stream_cache() -> None:
    try:
        from app.plugins.wikipedia import source
        with source._stream_lock:
            source._stream_cache.clear()
    except Exception:   # noqa: BLE001 — another plugin: nothing to clear
        pass


def measure(collection, rows: list[dict], profile: int) -> dict:
    from app.engines import plugin_io
    plugin = collection.plugin_instance()
    clear_stream_cache()
    spans = Counter()
    by_kind: dict[str, list[float]] = {}
    failed = Counter()
    prof = cProfile.Profile() if profile else None
    t_all = time.perf_counter()
    for row in rows:
        span = plugin_io.work_span(plugin, row)
        if span is not None:
            spans[span[0]] += 1
        t = time.perf_counter()
        try:
            if prof is not None:
                prof.enable()
            plugin_io.metadata(plugin, row)
        except Exception as e:   # noqa: BLE001 — counted, as the stage would defer or err
            failed[type(e).__name__] += 1
        finally:
            if prof is not None:
                prof.disable()
        by_kind.setdefault(kind_of(row), []).append(time.perf_counter() - t)
    took = time.perf_counter() - t_all
    out = {
        "collection": collection.name,
        "parser_version": getattr(getattr(collection.codex, "parser", None), "version", None),
        "plugin": f"{type(plugin).__module__}.{type(plugin).__name__}",
        "plugin_parser": getattr(plugin, "PARSER_VERSION", None),
        "tables": getattr(plugin, "TABLES", None),
        "archive_superseded": getattr(plugin, "ARCHIVE_SUPERSEDED", None),
        "docs": len(rows),
        "ms_per_doc": round(1000 * took / max(1, len(rows)), 2),
        "by_kind": {k: {"docs": len(v), "ms_per_doc": round(1000 * sum(v) / len(v), 2)}
                    for k, v in sorted(by_kind.items())},
        "spans": len(spans),
        "docs_per_span": round(len(rows) / max(1, len(spans)), 2),
        "failed": dict(failed),
    }
    if prof is not None:
        s = io.StringIO()
        pstats.Stats(prof, stream=s).sort_stats("tottime").print_stats(profile)
        out["profile"] = s.getvalue().splitlines()[-(profile + 2):]
    return out


def read_uids(path: Path) -> list[str]:
    """A `--save-uids` file: one uid a line, blanks skipped, order kept."""
    return [u for u in (line.strip() for line in path.read_text(encoding="utf-8").splitlines()) if u]


def _parse_anything(unpatched: bool):
    """mwparserfromhell's own `parse_anything` while measuring, or nothing."""
    if not unpatched:
        return contextlib.nullcontext()
    from app.plugins.wikipedia import mwp_imports
    return mwp_imports.original()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("collection")
    ap.add_argument("--against", help="parse the same uids through this collection's plugin instance")
    ap.add_argument("-n", type=int, default=2000)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--profile", type=int, default=0, metavar="N")
    ap.add_argument("--uids", metavar="FILE", help="measure these uids (one a line), not the pending ones")
    ap.add_argument("--save-uids", metavar="FILE", help="write the sample's uids, one a line")
    ap.add_argument("--unpatched", action="store_true",
                    help="parse with mwparserfromhell's own parse_anything (mwp_imports.original())")
    a = ap.parse_args(argv)
    from app.engines import collections as collections_mod
    c = collections_mod.by_name(a.collection)
    if c is None:
        raise SystemExit(f"{a.collection}: no such collection")
    if a.uids:
        rows = rows_by_uid(c, read_uids(Path(a.uids)))
        selection = f"uids of {a.uids}"
    else:
        rows = pending_rows(c, a.n, a.retries)
        selection = "rdf pending, index order"
    if a.save_uids:
        Path(a.save_uids).write_text("".join(f"{r['uid']}\n" for r in rows), encoding="utf-8")
    report = {"sample": {"from": c.name, "selection": selection, "docs": len(rows),
                         "kinds": dict(Counter(kind_of(r) for r in rows)),
                         "mwparserfromhell": "unpatched" if a.unpatched else "as deployed"}}
    with _parse_anything(a.unpatched):
        report["runs"] = [measure(c, rows, a.profile)]
        if a.against:
            other = collections_mod.by_name(a.against)
            if other is None:
                raise SystemExit(f"{a.against}: no such collection")
            theirs = rows_by_uid(other, [r["uid"] for r in rows])
            report["runs"].append(measure(other, theirs, a.profile))
            report["against_kinds"] = dict(Counter(kind_of(r) for r in theirs))
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
