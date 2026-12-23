"""THE RDF STAGE (07 §7.6): a document parsed into its records and catalogue
rows — one document, or a batch of peers through the parse pool."""
from __future__ import annotations

import time
from app.engines import parallel, plugin_io
from app.store import catalog, config, fts, issues as issues_mod
from app.node import sizing
from app.node import worker_shared


_RDF_BATCH_PEERS = (
    "SELECT * FROM documents WHERE in_scope=1 AND rdf_done=0 AND error IS NULL "
    "AND retries<? AND uid<>? LIMIT ?")


def _rdf_one(con, row, collection, plugin, now: int, meta: dict | None = None,
             left: dict[str, list[int]] | None = None, targets: set[str] | None = None) -> tuple:
    if meta is None:
        meta = plugin_io.metadata(plugin, row)
    # A LANGUAGE THAT LEAVES ITS TEXT-INDEX GROUP (architecture's review of
    # #776; München, pubmed 2026-11-19: ~297k documents held in "en" and in
    # their own group). A document the text index has written whose new
    # language's groups leave one of its old language's: its rows there are
    # deleted by the caller, that writer committed BEFORE this batch's SQLite
    # commit (`left`), and its fts is done again in this same UPDATE — its
    # re-index writes the new group alone, which deletes and inserts there
    moved = False
    if left is not None and (row["fts_done"] or (row["fts_version"] or 0) > 0):
        gone = set(fts.groups_for_lang(collection, row["lang"])) - set(fts.groups_for_lang(collection, meta["lang"]))
        for g in gone:
            left.setdefault(g, []).append(int(row["native_id"]))
        moved = bool(gone)
    from app.ask import work_kind
    con.execute(
        "UPDATE documents SET title=?,authors=?,lang=?,subjects=?,bookshelves=?,"
        "work=?,work_kind=?,work_kind_basis=?,work_kind_v=?,rdf_done=1,updated_at=?"
        + (",fts_done=0" if moved else "") + " WHERE uid=?",
        (meta["title"], meta["authors"], meta["lang"], meta["subjects"],
         meta["bookshelves"], plugin_io.work_identity(meta),
         *work_kind.row_values(collection, meta["subjects"], meta["bookshelves"]), now, row["uid"]))
    if meta.get("validity"):
        # one record per Expression (app/engines/validity.py): this version joins its
        # Work's chain; a neighbour whose end or `shown` moved has its stage
        # marks reset here, in this transaction, so its index rows follow
        from app.engines import validity
        # the other Works its statements touch wait for the batch's end, each
        # recomputed once (`targets`; validity.recompute_many)
        validity.record(con, row["uid"], int(row["native_id"]), meta["validity"],
                        day=validity.today(collection), targets=targets)
    else:
        # a re-parse that states no start any more leaves the chain (one
        # primary-key read when it held none; app/engines/validity.py `forget`)
        from app.engines import validity
        if validity.declared(collection) is not None:
            validity.forget(con, row["uid"], day=validity.today(collection))
    # The catalog index's row (app/store/catalog.py), keyed on the document's
    # rowid and written by the caller before the marks commit. (The SQLite
    # FTS5 catalog it replaced was written here until 2026-09-19.)
    rowid = con.execute("SELECT rowid FROM documents WHERE uid=?", (row["uid"],)).fetchone()[0]
    return (rowid, meta["title"], meta["authors"], meta["subjects"], meta["lang"])


#: her writer's parse written onto her row: guarded on her row being the
#: one read (unparsed, the same record version, no error since)
_COPY_PARSE = (
    "UPDATE documents SET title=?,authors=?,lang=?,subjects=?,bookshelves=?,work=?,"
    "work_kind=?,work_kind_basis=?,work_kind_v=?,rdf_done=1,fts_done=?,updated_at=? "
    "WHERE rowid=? AND +uid=? AND rdf_done=0 AND content_hash IS ? AND txt_hash IS ? "
    "AND path IS ? AND mtime IS ? AND size IS ? AND error IS NULL")


def copies_parse(collection) -> bool:
    """A sister reading her sister's text index takes her sister's parse
    (ONE PARSE, operator 2026-12-23: A) — except where the parse writes a
    validity chain (app/engines/validity.py: its neighbours' marks are reset
    by her own manifest's statements), which she parses herself."""
    from app.hold import text_index
    from app.engines import validity
    r = text_index.role(collection)
    return r.reader and not r.withheld and validity.declared(collection) is None


def copy_parse(con, collection, role, rows: list, *, now: int | None = None) -> list:
    """ONE PARSE: her writer's parse of each row she has not parsed, where
    it holds the same record parsed (text_index.parses_of), written as her
    rdf stage writes it — the rdf columns (`work_kind` by her own rules),
    her catalogue row, the issues her writer's parse met — in one `BEGIN
    IMMEDIATE` per COPY_BATCH, the catalogue committed before the marks
    (invariant 2). `rows` are dicts: a row taken is marked parsed in place
    (and its fts mark dropped where its language left a group, as
    `_rdf_one` does). Returns the rows taken. A catalogue that cannot be
    written is a deferral: nothing marked, her uids pushed again."""
    from app.ask import work_kind
    from app.hold import text_index
    if not copies_parse(collection):
        return []
    plan = text_index.parses_of(role, rows)
    if not plan:
        return []
    plugin = collection.plugin_instance()
    checks = plugin_io.metadata_checks(plugin)
    codes = issues_mod.declared(plugin)
    found = text_index.issues_of(role, [row["uid"] for row, _ in plan]) if checks else {}
    now = int(time.time()) if now is None else now
    t0 = time.monotonic()
    taken: list = []
    own = not con.in_transaction
    for i in range(0, len(plan), text_index.COPY_BATCH):
        part = plan[i:i + text_index.COPY_BATCH]
        done, entries, moved = [], [], set()
        if own:
            con.execute("BEGIN IMMEDIATE")
        try:
            for row, w in part:
                was = bool(row["fts_done"]) or (row["fts_version"] or 0) > 0
                left = was and bool(set(fts.groups_for_lang(collection, row["lang"]))
                                    - set(fts.groups_for_lang(collection, w["lang"])))
                cur = con.execute(_COPY_PARSE, (
                    w["title"], w["authors"], w["lang"], w["subjects"], w["bookshelves"], w["work"],
                    *work_kind.row_values(collection, w["subjects"], w["bookshelves"]),
                    0 if left else row["fts_done"], now, int(row["rid"]), row["uid"],
                    row["content_hash"], row["txt_hash"], row["path"], row["mtime"], row["size"]))
                if not cur.rowcount:
                    continue
                done.append(row)
                if left:
                    moved.add(row["uid"])
                entries.append((int(row["rid"]), w["title"], w["authors"], w["subjects"], w["lang"]))
            if done and checks:
                issues_mod.record_many(
                    con, [(row["uid"], [(c, d) for c, d in found.get(row["uid"], []) if c in checks])
                          for row in done],
                    codes=codes, checked=checks, now=now)
            # the catalogue before the marks commit, as the rdf stage writes it
            catalog.write(collection, entries)
            if own:
                con.execute("COMMIT")
        except catalog.CatalogUnavailable:
            if own and con.in_transaction:
                con.execute("ROLLBACK")
            text_index.queue_of(collection.manifest_path).push([row["uid"] for row, _ in plan[i:]])
            break
        except BaseException:
            if own and con.in_transaction:
                con.execute("ROLLBACK")
            raise
        for row in done:
            row["rdf_done"] = 1
            if row["uid"] in moved:
                row["fts_done"] = 0
        taken += done
    if taken:
        took = time.monotonic() - t0
        worker_shared._batch_log(con, "rdf", collection,
                   f"took {len(taken)} documents' parse from {role.writer}, which parsed the same "
                   f"records ({took:.2f}s)", docs=len(taken), secs=took, emit=True)
    return taken


def batch_docs(collection, stage: str, default: int) -> int:
    """How many documents this stage should take, from what they have
    actually cost here (app/node/sizing.py). The configured count is the STARTING
    point — not the floor: a collection whose documents cost 14-37 s each
    (gutenberg) must be able to take one at a time, which is why `lo` is 1.
    What stops a batch collapsing to the floor is the sizer modelling the
    FIXED cost of a batch instead of charging it to the documents."""
    return sizing.sizer().size(
        worker_shared._batch_key(collection, stage), target_s=config.BATCH_TARGET_S,
        default=default, lo=1, hi=max(default, 1) * 20,
        ceiling_s=config.BATCH_CEILING_S)


def stage_rdf(con, row, collection) -> None:
    """Extract metadata for `row`, and for as many other rdf-pending
    documents as RDF_BATCH_DOCS allows, through ONE transaction — opened
    HERE, after the parse, and committed by the caller (_execute_step).

    Profiled live on pubmed: 95% of a warm rdf step was SQLite, not parsing
    (0.8 ms) — the UPDATE against a 33M-row table plus the catalog_fts FTS5
    delete/insert, committed per document. Batching commits each dirty page
    once per batch and lets FTS5 buffer, the same economics as stage_fts.

    Invariant 2 holds because the enclosing transaction is all-or-nothing:
    a crash mid-batch marks nothing, and a re-run repeats delete-then-insert
    keyed on uid. Only `row` may fail the round — or, `row` deferred, the
    peer that leads in its place (`_lead`) — a peer that cannot be
    parsed is skipped, keeps its pending state, and records its own error
    when its own turn comes. Peers arrive in insertion order (no ORDER BY),
    which is discovery order, which is container order — so the container
    cache stays hot across the batch.
    """
    plugin = collection.plugin_instance()
    now = int(time.time())
    t0 = time.monotonic()
    peers = []
    want = batch_docs(collection, "rdf", config.RDF_BATCH_DOCS)
    if want > 1:
        peers = con.execute(
            _RDF_BATCH_PEERS,
            (config.MAX_RETRIES, row["uid"], want - 1)).fetchall()
    worker_shared._prefetch_ahead(con, collection, "rdf", row)
    # the batch's parse goes to the PARSE POOL (amendment 47); the writes
    # stay here, inside the caller's transaction. In the worker's rounds it
    # stops at a part boundary with the worker or its mode (P7, `_execute_step`)
    metas = parallel.metadata_for_rows(collection, [row, *peers])
    ok, first = metas[0]
    lead = row
    if not ok:
        if not worker_shared._deferred_row(first) or not any(o for o, _m in metas[1:]):
            parallel.raise_for(first)        # unguarded: its failure IS the round's
        # THE SELECTED ROW DEFERRED (P1 of the 2026-11-21 review): it stays
        # pending, untouched, and costs itself — never its batch, which a
        # large act deferred round after round would otherwise hold back for
        # as long as the lane is busy. The first peer that answered leads, and
        # answers for the batch's failure in its place (`_lead`)
        i = next(i for i, (o, _m) in enumerate(metas) if o)
        lead, first = peers[i - 1], metas[i][1]
        worker_shared._lead.uid = lead["uid"]
    # THE WRITE LOCK BEGINS HERE, not before the parse (CLAUDE.md: long
    # non-DB work stays outside the transaction). The pool round trip above
    # is the batch's long part — 51.7 s for 2,000 documents, measured on the
    # node 2026-09-23 — and it used to run inside `BEGIN IMMEDIATE`, so
    # every other writer of this manifest (the discovery scan, the event
    # log, an acquire) queued behind a parse. stage_fts has opened its lock
    # late since the genome collection wedged its manifest for 68 minutes
    # the same way; this is that fix on the other stage. Only the writes
    # below need the lock, and they are seconds for a batch.
    if not con.in_transaction:               # direct callers wrap the stage
        con.execute("BEGIN IMMEDIATE")
    left: dict[str, list[int]] = {}       # group -> the documents whose language left it
    # the Works the batch's statements and closures touch, recomputed ONCE each
    # after the batch (architecture's review of #799, 2026-11-23: recomputed
    # per recorded version, each re-reading every statement on the target,
    # 40 amending acts in 24 languages took 27 s inside this transaction)
    targets: set[str] = set()
    entries = [_rdf_one(con, lead, collection, plugin, now, meta=first, left=left, targets=targets)]
    # the origin's inconsistencies each read met (06 §6.1, amended
    # 2026-10-25), recorded in this same transaction for the codes the read
    # checks — `None` when a plugin's lazy read says nothing about them
    found = [(lead["uid"], first["issues"])] if first.get("issues") is not None else []
    n = 1
    for peer, (ok, meta) in zip(peers, metas[1:]):
        if not ok or peer is lead:
            continue                        # a peer never fails the round
        try:
            entries.append(_rdf_one(con, peer, collection, plugin, now, meta=meta, left=left, targets=targets))
            n += 1
        except Exception:   # noqa: BLE001
            continue
        if meta.get("issues") is not None:
            found.append((peer["uid"], meta["issues"]))
    if targets:
        from app.engines import validity
        validity.recompute_many(con, targets, day=validity.today(collection))
    if found:
        issues_mod.record_many(con, found, codes=issues_mod.declared(plugin),
                               checked=plugin_io.metadata_checks(plugin), now=now)
    # a sister reading a shared text index copies these documents' marks once
    # this commits (`_execute_step`, text_index.parsed)
    worker_shared._committed.rdf = [*([row["uid"]] if lead is row else []), *(p["uid"] for p in peers)]
    # the rows of a language's old group go, that writer committed before the
    # marks (as the catalog below): a rollback leaves rdf pending, and the
    # next pass finds the same old language and deletes again (a no-op)
    for g, ids in sorted(left.items()):
        fts.delete_books(g, ids, collection)
    # The catalog index is committed HERE, before the caller commits the
    # marks (invariant 2). A failure is CatalogUnavailable: the transaction
    # rolls back and the batch is deferred, never recorded as an error.
    catalog.write(collection, entries)
    took = time.monotonic() - t0
    sizing.sizer().record(worker_shared._batch_key(collection, "rdf"), n, took)
    worker_shared._batch_log(con, "rdf", collection,
               f"extracted {n} documents in one transaction ({took:.1f}s)"
               + ("" if lead is row else f"; {row['uid']} deferred, left pending "
                                         f"({str(metas[0][1].get('msg', ''))[:200]})"),
               docs=n, secs=took, emit=n > 1 or lead is not row)
