"""THE RDF STAGE (07 §7.6): a document parsed into its records and catalogue
rows — one document, or a batch of peers through the parse pool."""
from __future__ import annotations

import time
from app.engines import embed_select, one_text_pass, parallel, plugin_io
from app.store import catalog, config, fts, issues as issues_mod, one_text, sister_queries as _sq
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
    # an issue of a periodical is held back from the indexes and the encoder
    # until its title's text is given (app/engines/one_text_pass.py)
    work, sets, listed = plugin_io.work_identity(meta), "", True
    if embed_select.one_text(collection):
        work, sets, listed = one_text_pass.at_parse(con, collection, row["uid"], meta.get("one_text"),
                                                    meta["bookshelves"])
    con.execute(
        "UPDATE documents SET title=?,authors=?,lang=?,subjects=?,bookshelves=?,"
        "work=?,work_kind=?,work_kind_basis=?,work_kind_v=?,rdf_done=1,updated_at=?"
        + (",fts_done=0" if moved and "fts_done" not in sets else "") + sets + " WHERE uid=?",
        (meta["title"], meta["authors"], meta["lang"], meta["subjects"],
         meta["bookshelves"], work,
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
    return _entry(rowid, row, listed, meta)


def _entry(rowid: int, row, listed: bool, said) -> tuple | None:
    """What the catalogue index is given for a document just parsed: its entry;
    `(rowid,)`, its entry leaves; None, it has none and gets none (an issue held
    back, app/engines/one_text_pass.py)."""
    if listed:
        return rowid, said["title"], said["authors"], said["subjects"], said["lang"]
    return (rowid,) if row["fts_done"] or (row["fts_version"] or 0) > 0 else None


def _write_catalog(collection, entries: list[tuple | None]) -> None:
    catalog.write(collection, [e for e in entries if e is not None and len(e) > 1])
    catalog.delete_rows(collection, [e[0] for e in entries if e is not None and len(e) == 1])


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
    from app.hold import text_index
    if want > 1 and worker_shared._copies_parse(collection):
        # a copying sister parses only what no sister will (her own queue)
        peers = [p for p in text_index.own_parse_rows(con, collection, want - 1, config.MAX_RETRIES)
                 if p["uid"] != row["uid"]]
    elif want > 1:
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
    _write_catalog(collection, entries)
    took = time.monotonic() - t0
    sizing.sizer().record(worker_shared._batch_key(collection, "rdf"), n, took)
    worker_shared._batch_log(con, "rdf", collection,
               f"extracted {n} documents in one transaction ({took:.1f}s)"
               + ("" if lead is row else f"; {row['uid']} deferred, left pending "
                                         f"({str(metas[0][1].get('msg', ''))[:200]})"),
               docs=n, secs=took, emit=n > 1 or lead is not row)


#: guarded on the reader's row being the one read: the same record version
#: (hashes and discovery signature), its parse still pending, no error since
_COPY_PARSE = _sq.COPY_PARSE


#: how long one parse-copy round walks on through windows that take nothing
COPY_WALK_BUDGET_S = 1.0


def copy_round(con, collection) -> bool:
    """The rdf stage of a sister of a parse group (app/hold/parse_share.py):
    a sister's parse copied onto her documents where that sister holds the
    same record parsed — one parse of a corpus on the node however many
    sisters hold it (operator, 2026-12-20; 02 §2.7). The writer runs it too,
    before her own parse, so what a sister parsed while she was paused is
    taken, not parsed again.

    What is HERS is made here from the copied values, never copied: her
    catalogue rows (keyed on her rowids), work_kind (her rules), and for a
    collection that declares validity her chains (her versions, her day) —
    its statements are copied with the parse (`text_index.validity_of`) and
    recorded through `validity.record`, as her own parse would. A document
    whose language changed has its index marks reset; its old groups' rows
    are deleted here when the index is hers, and are her writer's to delete
    when she reads a sister's index. Invariant 2: the marks commit with the
    catalogue written before them, in one `BEGIN IMMEDIATE` per batch; a
    crash copies again. True when something was copied — a walk window that
    copied nothing is not progress."""
    from app.hold import parse_share, text_index
    from app.ask import work_kind
    from app.engines import validity
    g = parse_share.group(collection)
    if g.alone:
        return False
    # THE WALK GOES ON PAST WHAT IT CANNOT TAKE within COPY_WALK_BUDGET_S, as
    # the index copy's walk (node/worker.py `_fts_copy_round`, 2026-12-23): a
    # window that took nothing no longer ends the round before a sleep
    t0 = time.monotonic()
    end = t0 + COPY_WALK_BUDGET_S
    while True:
        rows, walked = text_index.parse_pending_rows(con, collection)
        if rows:
            plan, orphans = text_index.parse_split(g.sources, rows)   # the sisters' reads, outside the lock
            if orphans:
                # NO SISTER HOLDS THESE IN THE SAME VERSION (a slice only she holds, a
                # sister behind or ahead on her run): hers to parse, once
                text_index.own_parse(collection, orphans)
            if plan:
                break
        if not walked or time.monotonic() >= end:
            return False           # queued is not progress: her rdf selection takes them
    plugin = collection.plugin_instance()
    checked = plugin_io.metadata_checks(plugin)
    by_source: dict = {}
    for row, _w, src in plan:
        by_source.setdefault(src, []).append(row["uid"])
    found: dict[str, list] = {}
    for src, uids in by_source.items():
        found.update(text_index.issues_of(src, uids, checked))
    declares = validity.declared(collection) is not None
    stated = {row["uid"]: text_index.validity_of(src, row["uid"]) for row, _w, src in plan} if declares else {}
    names = dict(zip(g.sources, g.names))
    now = int(time.time())
    own = not con.in_transaction
    if own:
        con.execute("BEGIN IMMEDIATE")
    try:
        entries, done, used = [], [], set()
        left: dict[str, list[int]] = {}
        targets: set[str] = set()
        day = validity.today(collection) if declares else None
        for row, w, src in plan:
            moved = bool(row["fts_done"] or (row["fts_version"] or 0) > 0) and row["lang"] != w["lang"]
            work, sets, listed = w["work"], "", True
            if embed_select.one_text(collection):
                work, sets, listed = one_text_pass.at_parse(con, collection, row["uid"], one_text.read(work),
                                                            w["bookshelves"])
            cur = con.execute(
                _COPY_PARSE.format(fts=(",fts_done=0" if moved and "fts_done" not in sets else "") + sets),
                (w["title"], w["authors"], w["lang"], w["subjects"], w["bookshelves"], work,
                 *work_kind.row_values(collection, w["subjects"], w["bookshelves"]), now,
                 int(row["rid"]), row["uid"], row["content_hash"], row["txt_hash"],
                 row["path"], row["mtime"], row["size"]))
            if not cur.rowcount:
                continue
            if moved and not g.index_reader:
                # her own index: the old language's groups lose the document, as
                # stage_rdf's `left` (the writer's commit before the marks)
                gone = set(fts.groups_for_lang(collection, row["lang"])) - \
                    set(fts.groups_for_lang(collection, w["lang"]))
                for grp in gone:
                    left.setdefault(grp, []).append(int(row["native_id"]))
            if declares:
                meta = stated.get(row["uid"])
                if meta is not None:
                    validity.record(con, row["uid"], int(row["native_id"]), meta, day=day, targets=targets)
                else:
                    validity.forget(con, row["uid"], day=day)
            done.append(row["uid"])
            used.add(names.get(src, str(src)))
            entries.append(_entry(int(row["rid"]), row, listed, w))
        if targets:
            validity.recompute_many(con, targets, day=day)
        if done:
            issues_mod.record_many(con, [(u, found.get(u, [])) for u in done],
                                   codes=issues_mod.declared(plugin), checked=checked, now=now)
            for grp, ids in sorted(left.items()):
                fts.delete_books(grp, ids, collection)
            # the catalogue before the marks commit, as stage_rdf's (invariant 2)
            _write_catalog(collection, entries)
        if own:
            con.execute("COMMIT")
    except BaseException:
        if own and con.in_transaction:
            con.execute("ROLLBACK")
        raise
    if not done:
        return False
    # committed: her index copy may take these now, and her own sisters theirs
    text_index.parsed(collection, done)
    took = time.monotonic() - t0
    worker_shared._batch_log(con, "rdf", collection,
                             f"copied {len(done)} documents' parse from {', '.join(sorted(used))}, "
                             f"her sister{'s' if len(used) > 1 else ''} of one parse "
                             f"({took:.2f}s{', walking' if walked else ''})",
                             docs=len(done), secs=took, emit=True)
    return True
