"""The scheduling instrument — docs/notes/scheduling.md §7.

Everything here is READ-ONLY and safe on a live node. It exists because
six reworks of the scheduler were made by inspection instead of by
measurement, and each one missed what the next had to fix:

    python -m app.louise dev schedule-report --queries              plan + timing, hot queries
    python -m app.louise dev schedule-report --phases wikivec       where an archive pass goes
    python -m app.louise dev schedule-report --rates --seconds 120  documents/s per stage
    python -m app.louise dev schedule-report --pool                 parse pool health
    python -m app.louise dev schedule-report --shares               fair-share accounting
    python -m app.louise dev schedule-report --gpu --minutes 15     card busy, gaps, who held it
    python -m app.louise dev schedule-report --bench wikipedia --since 22:32 --until 22:47
                                                                    one collection's BEFORE/AFTER row
    python -m app.louise dev schedule-report --throughput --minutes 240
                                                                    the whole node's tokens/s, and by
                                                                    how many collections embedded at once
    python -m app.louise dev schedule-report --all                  all of the above

Run it INSIDE the worker container (it needs the manifests and the app):

    docker exec ix-louise-rag-worker-1 python -m app.louise dev schedule-report --all
"""
import argparse
import sys
import time
from pathlib import Path

from app.engines import collections as c_mod, parallel
from app.store import config, db, live_counts
from app.node import worker_publish
from app.node import worker_embed
from app.node import worker_fts
from app.node import worker_rdf
from app.node import worker_shared
from app.rage import bench as rage_bench, card_record
from app.bundles import genesis

BAD_PLAN = ("SCAN documents", "TEMP B-TREE", "LIST SUBQUERY", "CORRELATED")
SLOW_MS = 100.0


def _names(given):
    return given or [c.name for c in c_mod.load_all()]


def _unknown(given) -> list[str]:
    """The names given that name no collection on this node, each said with
    the held names that contain it. Every section skips a name it cannot
    find, so a short name printed nothing at all (2026-12-11: `--queries
    eurlex5 legi_f` on a node holding eurlex5-nemo-1024 and legi_f-nemo-1024
    cost München a rerun)."""
    held = [c.name for c in c_mod.load_all()]
    out = []
    for n in given:
        if n in held:
            continue
        near = [h for h in held if n.lower() in h.lower()]
        out.append(f"no collection named {n!r}" + (f"; held: {', '.join(near)}" if near else ""))
    return out


def _check(con, label: str, sql: str, params, *, sized_rows: int | None = None,
           allowed: tuple[str, ...] = ()) -> bool:
    """Plan + time one query. `sized_rows`: the query walks a rowid window
    that the WORKER sizes to a time target in its own process
    (app/node/sizing.py `note_window`), invisible from here. Its row is timed at
    the given width and judged on what it costs PER ROW: slow only if the
    narrowest window the worker may use would still miss the target. At
    the static width it read BAD on every collection of the live node
    (2026-12-11: 1,337–4,757 ms at 200k rows) while the worker paid ~0.1 s
    a round."""
    plan = " | ".join(r[3] for r in con.execute("EXPLAIN QUERY PLAN " + sql, params))
    t0 = time.perf_counter()
    try:
        con.execute(sql, params).fetchone()
        ms = (time.perf_counter() - t0) * 1000
        timing = f"{ms:9.1f} ms"
    except Exception as e:      # noqa: BLE001
        ms, timing = -1.0, f"FAILED {type(e).__name__}"
    # `allowed`: the plan words the query's row of app/manifest_queries.toml
    # admits, each with its reason there
    bad = [b for b in BAD_PLAN if b in plan and b not in allowed]
    sized = None
    if sized_rows and ms > 0:
        settles = int(sized_rows * SLOW_MS / ms)
        sized = f"sized: ~{min(settles, sized_rows):,} rows a round at {SLOW_MS:.0f} ms"
        if settles < worker_shared._REINDEX_WINDOW_MIN:
            bad.append(f"SLOW>{SLOW_MS:.0f}ms even at {worker_shared._REINDEX_WINDOW_MIN:,} rows")
    elif ms > SLOW_MS:
        bad.append(f"SLOW>{SLOW_MS:.0f}ms")
    print(f"  {'BAD ' if bad else 'ok  '}{label:36s} {timing}   {plan[:96]}")
    if sized:
        print(f"       ({sized})")
    if bad:
        print(f"       ^ {', '.join(bad)}")
    return not bad


def _table_rows(timed) -> list[tuple[str, str, tuple, tuple[str, ...]]]:
    """THE TABLE'S ROWS (app/manifest_queries.toml): every statement a round
    runs that the hand-kept list does not time, at the table's own
    parameters and the node's versions — a 2,000-row window from the first
    rowid, keys no manifest need hold. The list above was kept by hand and
    lacked most of what a round runs (2026-12-19: the residuals lookup that
    walked every document waiting for embedding was not on it). ONLY WHAT
    READS: a statement that writes is never run from here — its plan is the
    plan of the lookup beside it."""
    from tools import sql_cost
    have = {" ".join(sql.split()) for _, sql, _ in timed}
    node = {"$fts_v": config.FTS_VERSION, "$entity_v": config.ENTITY_VERSION, "$embed_v": config.EMBED_VERSION}
    out = []
    for q in sql_cost.load():
        sql = sql_cost.text_of(q)
        if q.runs == "round" and sql.lstrip().upper().startswith("SELECT") and " ".join(sql.split()) not in have:
            out.append((f"{q.sql} (table)", sql, sql_cost.bound(q, node), q.plan))
    return out


def queries(names) -> bool:
    """Plan + time every query the worker runs on its hot path."""
    ok = True
    for name in _names(names):
        col = c_mod.by_name(name)
        if col is None:
            continue
        con = db.connect(col)
        rows = con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        print(f"== {name} ({rows:,} documents)")
        anchor = con.execute(
            "SELECT rowid FROM documents WHERE in_scope=1 AND rdf_done=0 AND fts_done=0 "
            "AND embed_done=0 LIMIT 1").fetchone()
        fts_anchor = con.execute(
            "SELECT rowid FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done=0 "
            "AND embed_done=0 LIMIT 1").fetchone()
        top = con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
        checks = [
            ("rdf selection", worker_shared._RDF_PENDING, (config.MAX_RETRIES,)),
            ("fts selection (fresh)", worker_shared._FTS_FRESH, (config.MAX_RETRIES,)),
            ("fts backlog count", worker_embed._FTS_BACKLOG,
             (config.MAX_RETRIES, config.FTS_BATCH_DOCS)),
            # the phase controller's second watermark: it runs on the same
            # hot path, so it is checked on the same terms
            ("embed backlog count", worker_embed._EMBED_BACKLOG,
             (config.MAX_RETRIES, config.PHASE_EMBED_LOW)),
            ("rdf batch peers", worker_rdf._RDF_BATCH_PEERS, (config.MAX_RETRIES, "x", 999)),
            ("fts batch peers (fresh)", worker_fts._FTS_FRESH_PEERS,
             (config.MAX_RETRIES, "x", 999)),
            # NOTE: timed at the STATIC default width. The width the worker
            # actually uses is adapted in ITS process (app/node/sizing.py) and is
            # invisible from here, so this row is the "before" number by
            # construction — read `--shares` for the live widths.
            ("fts reindex window (default width)", worker_embed._FTS_REINDEX_WINDOWED,
             (0, min(worker_shared._REINDEX_WINDOW, top), config.MAX_RETRIES,
              config.FTS_VERSION, config.ENTITY_VERSION)),
            ("fts reindex peers", worker_fts._FTS_REINDEX_PEERS,
             (0, min(worker_shared._REINDEX_WINDOW, top), config.MAX_RETRIES,
              config.FTS_VERSION, config.ENTITY_VERSION, "x", 99)),
            ("archive eligible-in-range", genesis.eligible_in_range_sql(con),
             (1_000_000, 1_999_999)),
            ("archive pending-in-range", genesis.pending_in_range_sql(con),
             (1_000_000, 1_999_999)),
            ("local-archive seed window", genesis._CANDIDATES_PAGE_SQL,
             (0, genesis._SEED_WINDOW)),
            # by primary key, AT THE SIZE THE WORKER SENDS (pitfall 20: a list
            # of 500 is not planned like one of 2). Uids no manifest holds
            # cost a lookup each, as real ones do — and the whole range of
            # documents waiting for embedding if the scope's index is chosen
            (f"local-archive residuals ({worker_embed._RESIDUAL_PART} uids)",
             worker_embed._RESIDUAL_SQL.format(marks=",".join("?" * worker_embed._RESIDUAL_PART)),
             (*(f"no-such-uid-{i}" for i in range(worker_embed._RESIDUAL_PART)), config.MAX_RETRIES)),
        ]
        # the encoder's backfill with the archive's range held back — the
        # worker's own predicate, ONE window from the cursor's cold start
        # (-1) at the starting width: what a call pays per window
        ranges = worker_embed._covered_ranges(con, col)
        if ranges:
            spans_sql, span_params = genesis.in_spans_sql(ranges)
            checks.append(("embed backfill window (archive range held)",
                           worker_embed._BACKFILL_WINDOWED.format(covered="AND NOT " + spans_sql),
                           (-1, worker_embed._BACKFILL_WINDOW, config.MAX_RETRIES, *span_params, 64)))
        if anchor is not None:
            checks.append(("prefetch probe (rdf)", worker_shared._RDF_AHEAD,
                           (anchor[0], config.MAX_RETRIES, 40_000)))
        if fts_anchor is not None:
            checks.append(("prefetch probe (fts)", worker_shared._FTS_AHEAD,
                           (fts_anchor[0], config.MAX_RETRIES, 40_000)))
        reindex_rows = min(worker_shared._REINDEX_WINDOW, top)
        for label, sql, params in checks:
            sized = reindex_rows if label.startswith("fts reindex ") else None
            ok = _check(con, label, sql, params, sized_rows=sized) and ok
        for label, sql, params, allowed in _table_rows(checks):
            ok = _check(con, label, sql, params, allowed=allowed) and ok
        con.close()
    return ok


def phases(name: str) -> None:
    """Where an archive pass's time goes. Replays an ALREADY-APPLIED shard,
    so it reads exactly what a pass reads and writes nothing."""
    col = c_mod.by_name(name)
    if col is None or not col.genesis_archive:
        print(f"{name}: no genesis archive"); return
    from app.engines import licensing        # invariant 9: documents' text is parsed (audit)
    licensing.require_ack_or_exit(col, use="its documents are parsed")
    con = db.connect(col)
    row = con.execute(
        "SELECT shard FROM genesis_imports WHERE archive=? AND state IN ('applied','final') "
        "ORDER BY updated_at DESC LIMIT 1", (col.genesis_archive,)).fetchone()
    if row is None:
        print(f"{name}: no applied shard to replay"); return
    shard = row["shard"]
    archive = genesis.ARCHIVES[col.genesis_archive]
    cache_dir = (col.corpus_dir if archive.local
                 else col.manifest_path.parent / "genesis" / archive.archive_id)
    print(f"== {name}: replaying {shard}")
    t0 = time.perf_counter()
    rows_iter, _files = genesis._ADAPTERS[archive.adapter](
        Path(cache_dir) if archive.local else cache_dir, shard,
        genesis._not_on_disk,
        f"{col.plugin}:" if archive.local else archive.uid_prefix,   # as import_shard
        col, wanted=None)
    t_open = time.perf_counter() - t0
    t0 = time.perf_counter()
    n_docs = n_vecs = 0
    uids = []
    for uid, vecs in rows_iter:
        n_docs += 1
        n_vecs += len(vecs)
        if len(uids) < 200:
            uids.append(uid)
    t_stream = time.perf_counter() - t0
    print(f"  adapter open          {t_open:8.2f}s")
    print(f"  read vectors          {t_stream:8.2f}s   {n_docs} docs / {n_vecs} vectors "
          f"({n_vecs / max(t_stream, .001):.0f} vec/s)")
    t0 = time.perf_counter()
    for uid in uids:
        con.execute("SELECT uid, native_id, path, lang FROM documents WHERE uid=? "
                    "AND error IS NULL AND fts_done=1 AND embed_done=0", (uid,)).fetchone()
    per = (time.perf_counter() - t0) / max(len(uids), 1)
    print(f"  manifest lookup       {per * 1e3:8.2f} ms each  "
          f"(~{per * n_docs:.1f}s for the pass)")
    rows = [dict(r) for r in con.execute(
        "SELECT uid, native_id, path, lang FROM documents WHERE uid IN "
        f"({','.join('?' * len(uids[:100]))})", uids[:100])]
    if rows:
        t0 = time.perf_counter()
        parallel.chunks_for_rows(col, rows)
        per = (time.perf_counter() - t0) / len(rows)
        print(f"  chunk texts (pooled)  {per * 1e3:8.2f} ms each  "
              f"(~{per * n_docs:.1f}s for the pass) — pool: {parallel.health()}")
    print("  the remainder of the pass is WRITES: Lance delete+add per "
          f"{genesis.APPLY_BATCH_DOCS} docs, plus one ledger row per vector")
    con.close()


def rates(names, seconds: int, *, sleep=time.sleep, clock=time.monotonic) -> None:
    """Documents per second per stage: each collection's LIVE COUNTS read
    twice, `seconds` apart, each reading kept with the time it was made.

    The counts are the card's (app/store/live_counts.py: one row a manifest,
    kept exact by triggers at every write), so a reading costs one row
    whatever the collection holds, and a rate divides by the time between
    the two readings OF THAT COLLECTION (CLAUDE.md, "a count travels with
    the time it was true"). Until 2026-12-20 this summed four columns over
    `documents` — every manifest read whole, twice, wikidata's included —
    and divided by `seconds` while its two counts stood minutes apart; its
    first line came after the first pass, so with no terminal attached it
    printed nothing for minutes (München, the night the layout landed).

    A collection whose live counts have no base yet (no scan has run since
    its manifest was made) is SAID, not scanned: the card's scan sets it."""
    def snapshot() -> dict[str, tuple[float, dict[str, int] | None]]:
        out = {}
        for name in _names(names):
            col = c_mod.by_name(name)
            if col is None:
                continue
            con = db.connect(col)
            try:
                out[name] = (clock(), live_counts.read(con))
            finally:
                con.close()
        return out

    print(f"sampling {seconds}s ...", flush=True)
    first = snapshot()
    sleep(seconds)
    second = snapshot()
    print(f"{'collection':16s} {'rdf/s':>9s} {'fts/s':>9s} {'embed/s':>9s}   remaining (embed)")
    for name, (at, now) in second.items():
        was_at, was = first.get(name, (at, now))
        if now is None or was is None:
            print(f"{name:16s} no live counts yet: no scan has set their base (the card's scan does)")
            continue
        span = at - was_at
        r = {k: (now[k] - was[k]) / span if span > 0 else 0.0 for k in ("rdf_done", "fts_done", "embed_done")}
        left = now["in_scope"] - now["embed_done"]
        eta = f"{left / r['embed_done'] / 3600:.1f} h" if r["embed_done"] > 0 else "—"
        print(f"{name:16s} {r['rdf_done']:9.1f} {r['fts_done']:9.1f} {r['embed_done']:9.1f}   "
              f"{left:,} ({eta})", flush=True)


def pool_health() -> None:
    print("parse pool:", parallel.health())
    print(f"  PARSE_PROCESSES={config.PARSE_PROCESSES} "
          f"PARSE_TIMEOUT_S={config.PARSE_TIMEOUT_S} "
          f"PARSE_MAX_FAILURES={config.PARSE_MAX_FAILURES} "
          f"PARSE_TASKS_PER_CHILD={config.PARSE_TASKS_PER_CHILD}")
    print("  children alive: run `docker top <worker container> | grep -c spawn_main`")
    print("  a thread gone quiet: see docs/notes/scheduling.md §7 (py-spy sidecar)")


def shares(names, limit: int = 12) -> None:
    """What each collection actually GOT from each contended resource.

    Read out of the worker's own log rather than measured here: the
    scheduler's accounting lives in the worker process (app/engines/sched.py), and
    a second process cannot see it. The worker publishes a line per
    resource every SHARES_LOG_INTERVAL_S; this prints the most recent ones.

    READ WHERE THEY ARE WRITTEN (2026-12-20): the node's own log
    (state/node.sqlite, `db.node_lines`), where the worker has written its
    `sched` lines since 2026-11-28. This read each collection's manifest
    until then and after — the third reader left behind by that move, with
    `node show` and a question's trace (2026-12-18) — and said "nothing
    logged yet" on a node that logs every ten minutes (München, the night
    the layout landed). The lines are the node's: collections named on the
    command line keep the lines that name one of them.
    """
    print("=== shares (from the worker log; app/engines/sched.py accounting):")
    wanted = list(names or ())
    # the lines of one publication are a dozen; a named collection is in a
    # few of them, so read further back to find `limit` of its own
    rows = db.node_lines("sched", limit=limit * 20 if wanted else limit)
    if wanted:
        rows = [r for r in rows if any(n in r[2] for n in wanted)][:limit]
    seen = len(rows)
    for ts, _level, message in rows:
        print(f"  [{ts}] {message}")
    if not seen:
        print("  nothing logged yet — the worker publishes every "
              f"{worker_publish.SHARES_LOG_INTERVAL_S:.0f}s once a rotation has run,"
              "\n  and only for resources that had turns. SCHED_FAIR_SHARE=0"
              " disables the rotation entirely.")


def gpu(minutes: int, card: str | None = None) -> None:
    """The card, minute by minute, from the worker's record
    (app/rage/card_record.py): its mean busy, the seconds a query held the claim,
    the seconds with work waiting and of those the GAPS (card idle) and the
    LOST card time (Σ 1 − busy), and each collection's request-seconds held
    on the encoder gates. The targets are docs/notes/gpu-saturation-plan.md's:
    busy ≥ 90 % for one collection alone, gaps under 1 s a minute."""
    since = time.time() - minutes * 60
    rows = list(card_record.read(since))
    print(f"=== the card over the last {minutes} min ({len(rows)} s recorded, "
          f"{card_record.directory()}):")
    if not rows:
        print("  nothing recorded — the worker records only with GPU_PROBE_URL set "
              "and a probe answering GET /busy")
        return

    def line(label: str, w) -> str:
        busy = "   —  " if w.busy is None else f"{w.busy:6.1%}"
        held = ", ".join(f"{p} {s:.0f}" for p, s in sorted(w.served.items(), key=lambda x: -x[1]))
        return (f"  {label}  busy {busy}  query {w.query:3d}s  waiting {w.waiting:3d}s  "
                f"gaps {w.gaps:3d}s  lost {w.lost:5.1f}s  held: {held or '—'}")
    for w in card_record.summarize(rows, card=card):
        print(line(time.strftime("%H:%M", time.gmtime(w.start)) + "Z", w))
    total = card_record.summarize(rows, minute=False, card=card)[0]
    print(line("all   ", total))
    per_min = 60.0 / total.seconds if total.seconds else 0.0
    print(f"  gaps {total.gaps * per_min:.1f} s/min, lost {total.lost * per_min:.1f} s/min "
          f"(target: gaps under 1 s/min; busy ≥ 90 % for a collection alone)")


def parse_when(text: str, *, now: float | None = None) -> float:
    """A window's edge: seconds since the epoch, an ISO 8601 time (with its
    zone, else local), or HH:MM[:SS] today in the node's local time — the
    time the scheduling log writes."""
    import datetime as dt
    try:
        return float(text)
    except ValueError:
        pass
    if len(text) <= 8 and text.count(":") in (1, 2):
        parts = [int(x) for x in text.split(":")]
        base = dt.datetime.fromtimestamp(time.time() if now is None else now)
        t = base.replace(hour=parts[0], minute=parts[1],
                         second=parts[2] if len(parts) == 3 else 0, microsecond=0)
        return t.timestamp()
    return dt.datetime.fromisoformat(text).timestamp()


def bench(collection: str, since: float, until: float, *, card: str | None = None,
          as_json: bool = False) -> None:
    """One collection's row for a window (app/rage/bench.py), and the RAGE
    settings command a row measured alone can be recorded with."""
    import json
    from app.engines import embeddings
    r = rage_bench.row(collection, since, until, card=card)
    col = c_mod.by_name(collection)
    settings = None
    if col is not None:
        try:
            recipe = c_mod.recipe_for(col)
            settings = {"batch": embeddings.batch_size(recipe),
                        "concurrency": int(recipe.concurrency or 1)}
        except Exception:   # noqa: BLE001 — a row stands without its settings
            settings = None
    if as_json:
        print(json.dumps({**r.to_dict(), "settings_now": settings}))
        return
    print(rage_bench.text(r))
    if settings is not None:
        print(f"  RAGE settings now: batch {settings['batch']}, concurrency "
              f"{settings['concurrency']} (what the window ran with if nothing changed since)")
        cmd = rage_bench.record_command(r, **settings)
        print(f"  record it: {cmd}" if cmd else f"  not a setting's measurement: {rage_bench.why_not_recorded(r)}")


def throughput(since: float, until: float, *, card: str | None = None,
               as_json: bool = False) -> None:
    """The whole node's tokens a second for a window, and its minutes by
    how many collections were embedding in them (app/rage/bench.py)."""
    import json
    x = rage_bench.whole(since, until, card=card)
    found, left = rage_bench.levels(since, until, card=card)
    if as_json:
        print(json.dumps({"whole": x.to_dict(), "levels": [lv.to_dict() for lv in found],
                          "left_out": left}))
        return
    print(rage_bench.text_whole(x))
    for line in rage_bench.text_levels(found, left):
        print(line)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queries", action="store_true", help="plan + time the hot queries")
    ap.add_argument("--phases", metavar="COLLECTION", help="where an archive pass's time goes")
    ap.add_argument("--rates", action="store_true", help="documents/s per stage")
    ap.add_argument("--pool", action="store_true", help="parse pool health")
    ap.add_argument("--shares", action="store_true",
                    help="what each collection got from each resource")
    ap.add_argument("--gpu", action="store_true",
                    help="the card: busy, gaps and who held it, per minute")
    ap.add_argument("--minutes", type=int, default=15, help="the --gpu window")
    ap.add_argument("--card", help="the --gpu card's PCI address (default: the busiest)")
    ap.add_argument("--all", action="store_true",
                    help="queries + shares + rates + pool + gpu")
    ap.add_argument("--seconds", type=int, default=120, help="rates sampling window")
    ap.add_argument("--bench", metavar="COLLECTION",
                    help="one collection's row for a window: busy, tokens/s, chunks/s, lost, gaps, alone")
    ap.add_argument("--throughput", action="store_true",
                    help="the whole node's tokens/s for a window, and by how many "
                         "collections were embedding at once")
    ap.add_argument("--since", help="the --bench or --throughput window's start: HH:MM[:SS] local, "
                                    "ISO, or epoch (default: --minutes ago)")
    ap.add_argument("--until", help="its end (default: now)")
    ap.add_argument("--json", action="store_true", help="--bench or --throughput as one JSON line")
    ap.add_argument("collections", nargs="*")
    args = ap.parse_args(argv)
    if not any((args.queries, args.phases, args.rates, args.pool, args.shares,
                args.gpu, args.all, args.bench, args.throughput)):
        ap.print_help()
        return 2
    unknown = _unknown(args.collections)
    if unknown:
        for line in unknown:
            print(f"schedule-report: {line}", file=sys.stderr)
        return 2
    ok = True
    if args.queries or args.all:
        ok = queries(args.collections) and ok
    if args.phases:
        phases(args.phases)
    if args.shares or args.all:
        shares(args.collections)
    if args.rates or args.all:
        rates(args.collections, args.seconds)
    if args.pool or args.all:
        pool_health()
    if args.gpu or args.all:
        gpu(args.minutes, args.card)
    if args.bench or args.throughput:
        until = parse_when(args.until) if args.until else time.time()
        since = parse_when(args.since) if args.since else until - args.minutes * 60
        if args.bench:
            bench(args.bench, since, until, card=args.card, as_json=args.json)
        if args.throughput:
            throughput(since, until, card=args.card, as_json=args.json)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
