"""One source's origin, harvested into a folder BEFORE its collection exists.

    python3 -m tools.harvest_origin internetculturale DIR [--profile full] [--ack SHA256] [--dry-run]

A collection's Codex fixes its fields for its life, so they are decided on the
whole origin and not on a sample: the corpus is fetched first. This is the
node's own fetch (app/acquire/engine.py: its licence gate, budget, disk check
and resume) under a folder that is no collection yet:

    DIR/corpus/           the origin's files, where the collection's `corpus`
                          will point: its first pass adopts what it finds here
    DIR/fetch.sqlite      the fetch's own rows
    DIR/ack.json          the acknowledgement of the source's terms

`--ack` acknowledges the terms text by its sha256; without a recorded one
nothing is asked of the origin (invariant 9). Run it under
deploy/supervise-pass.sh, whose exit codes it gives (07 §7.7): 0 complete, 1 a
file failed, 2 refused, 3 not complete yet (the origin away, or records still
missing) — run again and it goes on — and 130 stopped after its unit.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tools.harvest_origin")
    ap.add_argument("source")
    ap.add_argument("dir", type=Path)
    ap.add_argument("--profile", default="full")
    ap.add_argument("--ack", metavar="SHA256", help="acknowledge the terms text with this sha256")
    ap.add_argument("--dry-run", action="store_true", help="say what would be fetched, and stop")
    a = ap.parse_args(argv)

    from app.acquire import engine, transport_https
    from app.acquire.spec import TransferAborted, TransportError
    from app.acquire.specs import ACQUIRE_REGISTRY
    from app.engines import collections, licensing
    from app.hold import records_fetch
    from app.store import db

    spec = ACQUIRE_REGISTRY.get(a.source)
    if spec is None or a.profile not in spec.profiles:
        print(f"no source {a.source!r} with a profile {a.profile!r}; the sources: "
              f"{', '.join(sorted(ACQUIRE_REGISTRY))}", file=sys.stderr)
        return 2
    a.dir.mkdir(parents=True, exist_ok=True)
    ack_file = a.dir / "ack.json"
    terms = licensing.terms_sha256(spec.terms_text_path)
    if a.ack:
        if a.ack.removeprefix("sha256:") != terms:
            print(f"REFUSED: {spec.terms_text_path} is sha256:{terms}, not {a.ack}", file=sys.stderr)
            return 2
        ack_file.write_text(json.dumps({"terms_sha256": terms, "at": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n", encoding="utf-8")
    ack = json.loads(ack_file.read_text(encoding="utf-8")) if ack_file.is_file() else None
    collection = collections.Collection(
        name=a.source, plugin=a.source, profile=a.profile, embed_mode_default=None,
        corpus_dir=a.dir / "corpus", manifest_path=a.dir / "fetch.sqlite", fts_dir=a.dir / "fts",
        lance_dir=a.dir / "lance", acquire_enabled=True,
        license_ack=f"{ack['at']}/{ack['terms_sha256']}" if ack else None)
    if licensing.state_for(collection, spec) == licensing.MISSING:
        print(f"REFUSED: {a.source} is under terms to acknowledge first: read {spec.terms_text_path}, then "
              f"run again with --ack {terms}", file=sys.stderr)
        return 2
    collection.corpus_dir.mkdir(parents=True, exist_ok=True)
    con = db.connect(collection)
    try:
        if a.dry_run:
            records_fetch.hangup_is_ctrl_c()
            plan = engine.plan_acquisition(con, collection, spec, a.profile)
            print(f"{plan.files_pending:,} of {plan.files_total:,} file(s) to fetch")
            return 0
        stop = threading.Event()
        records_fetch.route_stop_signals(lambda *_: stop.set())
        try:
            got = engine.run_acquisition(con, collection, spec, a.profile, stop=stop)
        except engine.DiskPreflightError as e:
            print(f"REFUSED: {e}", file=sys.stderr)
            return 2
        except TransferAborted:
            return 130
        except (engine.ListingDeferred, transport_https.ListingDeferred, TransportError) as e:
            print(f"deferred: {e}", file=sys.stderr)
            return 3
        for r in con.execute("SELECT message FROM events ORDER BY rowid DESC LIMIT 12").fetchall()[::-1]:
            print(f"  {r['message']}")
        done = con.execute("SELECT count(*) FROM fetch_files WHERE source_id=? AND fetch_done=1",
                           (spec.source_id,)).fetchone()[0]
        listed = json.loads(db.get_control(con, engine.LISTING_KEY) or "{}").get("files_total")
        print(f"fetched={got['fetched']} failed={got['failed']}; {done:,} of {listed or 0:,} file(s) held")
        if stop.is_set():
            return 130
        if got["failed"]:
            return 1
        return 0 if done >= (listed or 0) else 3
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
