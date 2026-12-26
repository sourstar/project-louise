"""THE TEXT-INDEX STAGE (07 §7.6): a document's chunks into the text index —
fresh documents and the reindex after a change of chunker — with its
look-ahead (app/node/lookahead.py): the batches read and cut while the
previous one is written."""
from __future__ import annotations

import threading
import time
from collections import deque
from app.engines import parallel, entities
from app.store import config, db, fts, one_text
from app.node import lookahead, sizing
from app import refs
from app.bundles import genesis as bundle_genesis
from app.node import worker_shared


#: how many recent documents the median is taken over
FTS_MEDIAN_DOCS = 256


def _fts_measured(collection, doc_chunks: list[int], seconds: float) -> None:
    """What a text-index batch cost: its chunks to the sizer, each
    document's chunk count to the median `fts_sizes` divides by."""
    key = worker_shared._batch_key(collection, "fts")
    sizing.sizer().record(key, sum(doc_chunks), seconds)
    if doc_chunks:
        with worker_shared._fts_cpd_lock:
            worker_shared._fts_doc_chunks.setdefault(key, deque(maxlen=FTS_MEDIAN_DOCS)).extend(
                int(n) for n in doc_chunks)


# Every peer query carries the row's ROWID (`rid`): the marks find each row
# by it (`_MARK_INDEXED`), never by a descent of the uid index.
_FTS_BATCH_PEERS = (
    "SELECT rowid AS rid, * FROM documents WHERE in_scope=1 AND rdf_done=1 AND error IS NULL "
    "AND retries<? AND (fts_done=0 OR fts_version<? OR entity_version<?) "
    "AND uid<>? LIMIT ?")

# The batch's peers, split for the same reason the SELECTION is split: the
# `OR` above cannot use fts_done, so on a collection whose fresh work has
# just run out it walked the whole (in_scope, rdf_done) range to fill a
# batch — 19.3 s on wikivec, 15.9 s on wikipedia, measured. Fresh peers are
# an index prefix (0.4 ms); re-index peers stay inside the window the
# selection is walking (_next_reindex).
_FTS_FRESH_PEERS = (
    "SELECT rowid AS rid, * FROM documents WHERE in_scope=1 AND rdf_done=1 AND fts_done=0 "
    "AND error IS NULL AND retries<? AND uid<>? LIMIT ?")
_FTS_REINDEX_PEERS = (
    "SELECT rowid AS rid, * FROM documents WHERE rowid>? AND rowid<=? "
    "AND +in_scope=1 AND +rdf_done=1 AND +fts_done=1 "
    "AND error IS NULL AND retries<? AND (fts_version<? OR entity_version<?) "
    "AND uid<>? LIMIT ?")


def _fts_peers(con, collection, row, limit: int):
    """Batch peers for the selected fts document — fresh or re-index."""
    if limit <= 0:
        return []
    keys = row.keys() if hasattr(row, "keys") else row
    if not ("fts_done" in keys and row["fts_done"]):
        return con.execute(_FTS_FRESH_PEERS,
                           (config.MAX_RETRIES, row["uid"], limit)).fetchall()
    state = worker_shared._reindex_cursor.get(str(collection.manifest_path) if collection is not None else "")
    if state is None:
        # a direct caller (tests, tools) that did not come through the
        # windowed selection: the unwindowed query is correct, just slower
        return con.execute(_FTS_BATCH_PEERS,
                           (config.MAX_RETRIES, config.FTS_VERSION, config.ENTITY_VERSION,
                            row["uid"], limit)).fetchall()
    start = state[2]
    # THE WIDTH THE SELECTION WALKS, never the static default: the sizer
    # narrows the selection's window to REINDEX_PROBE_TARGET_S, and peers
    # read at the default 200k paid what the sizer had just stopped paying
    # whenever the window's matches were too few to fill the limit —
    # schedule-report on the live node, 2026-12-11: 102–584 ms a batch at
    # 200k (legi_f 584.1 ms), against the selection's 0.1 s target
    width = sizing.sizer().window(worker_shared._reindex_key(con, collection), default=worker_shared._REINDEX_WINDOW,
                                  lo=worker_shared._REINDEX_WINDOW_MIN, hi=worker_shared._REINDEX_WINDOW_MAX)
    end = min(start + width, state[3])
    return con.execute(_FTS_REINDEX_PEERS,
                       (start, end, config.MAX_RETRIES, config.FTS_VERSION,
                        config.ENTITY_VERSION, row["uid"], limit)).fetchall()


#: THE MARK, by the row's integer key. Its columns and values are what the
#: stage always wrote; what changed (2026-11-07) is how the row is found. By
#: `uid=?` every mark first descended the uid index
#: (sqlite_autoindex_documents_1) to learn the rowid the selection had
#: already read: 21.4 page fetches a mark against 17.5 by rowid, measured on
#: a 4 M-row synthetic manifest (scheduling-log.md, 2026-11-07). `+uid=?` is
#: checked on the row the rowid found — the unary plus keeps the uid index out
#: of the plan (scheduling.md §5, 20) — so a rowid that no longer holds that
#: document marks nothing, and the document is indexed again (invariant 2).
#: Rowids are stable (nothing VACUUMs a manifest, invariant 6); a deleted
#: row's id can still be reused, which is what the uid check is for.
_MARK_INDEXED = (
    "UPDATE documents SET fts_done=1,fts_version=?,entity_version=?,chunks=?,tokens=?,"
    "updated_at=? WHERE rowid=? AND +uid=?")


def _mark_indexed_many(con, marks, now: int) -> None:
    """The batch's marks in ONE statement, in rowid order. `marks`: one
    (rid, uid, chunks, tokens) per document, every one of them already
    committed to the text index (invariant 2: index, commit, THEN mark).

    executemany, not a loop of executes: one statement prepared once and
    stepped per row (pysqlite's own batching), and the B-tree walked forward
    — the table, and idx_documents_scope, whose entry moves with fts_done.
    The SELECTIONS already return their rows in rowid order (the scope
    index's tail); the sort makes it a property instead of a coincidence."""
    con.executemany(_MARK_INDEXED, sorted(
        ((config.FTS_VERSION, config.ENTITY_VERSION, n_chunks, n_tokens, now, int(rid), uid)
         for rid, uid, n_chunks, n_tokens in marks),
        key=lambda m: m[-2]))


def _with_rid(con, row) -> dict:
    """`row` as a dict carrying its rowid (`rid`): the peer queries select it;
    the round's own row (`_FTS_FRESH`, `_next_reindex`) is looked up once. A
    row gone meanwhile has None, and is then not marked (it is not there)."""
    out = dict(row)
    if out.get("rid") is None:
        got = con.execute("SELECT rowid FROM documents WHERE uid=?", (out["uid"],)).fetchone()
        out["rid"] = int(got[0]) if got is not None else None
    return out


# ---- the text-index stage's LOOK-AHEAD (app/node/lookahead.py) ------------------
#
# MEASURED FIRST (München, 2026-11-07, wikipedia fts at ~503 documents a
# second): the pipeline thread spent 52.4 % of its time waiting on the parse
# pool and 44.6 % writing the batch's marks and tags, one after the other, so
# the children idled while it wrote. The next batch is now handed to the pool
# BEFORE this batch's index commit and marks, and taken on the next round.
#
# WHICH ROWS. The next batch is what the next round's selection would take,
# so it starts at the lowest pending row — the row `_FTS_FRESH` returns:
#   1. what THIS batch's selection leaves unwritten: the peers past the chunk
#      cap, their parse CARRIED (it used to be thrown away and done again —
#      wikipedia's batches stop at the cap, a median 20,002 chunks), and the
#      peers that failed, parsed again (as their own turn always did);
#   2. then the pending rows after the selection's last rowid, walked by the
#      scope index from that rowid (`_FTS_NEXT`): the rows of this batch,
#      still unmarked, are behind the cursor, so nothing is taken twice.
# Fresh batches only (never a re-index), of ONE CLASS: the scope index orders
# the pending rows by `embed_done` and then by rowid, so the rows not yet
# embedded come first and the embedded ones after them, each class in rowid
# order. A chain walks the class of the batch that started it (`Chain.kind`).
#
# THE EMBEDDED CLASS WAS LEFT OUT UNTIL 2026-11-24, and that was a whole
# collection's text index: a CARRIED collection's rows (a re-creation, a
# rechunk — M1's four legal collections) are embedded before their text is
# indexed, so no batch of theirs was ever parsed ahead. München, EUR-Lex5.next,
# 21:55–22:09Z: 0 of 21 batch lines "parsed ahead", no fts-ahead thread, the
# pipeline thread in `parallel.compute` in 8 dumps of 10, the pool's children
# idle 88 % of their time; 374 s of the stage's 613 s (841 s of wall) were the
# thread waiting for its own batch's parse, beside 252 s of rdf it could have
# hidden them behind (docs/notes/scheduling.md §5, pitfall 22).
#
# TAKEN ONLY WHEN IT IS STILL TRUE. The next round takes it only if its own
# selected row is the one the look-ahead starts at; and every row is read
# again by rowid before it is written (`_FTS_RECHECK`): a row that changed
# meanwhile (a rescan, an imported bundle) is not written from the old parse —
# it is parsed again in the batch after, from its new state, or left alone
# when it is no longer pending. Anything else abandons the look-ahead and the
# stage selects and parses as it always did.
#
# A CHAIN, NOT ONE BATCH (2026-11-07, after the AFTER of #346: 512 / 482
# docs/s against ~503, the pool 5.8-6.5 of 11 slots in flight). The look-ahead
# is a `lookahead.Chain` of links, each an `Ahead` computing the moment it is
# added, held up to `_FTS_AHEAD_BATCHES` batches of rows:
#   - after a batch: its carry at the head, then the rows after the cursor;
#   - after an rdf COMMIT (`_fts_after_rdf`): the rows it just made pending.
# The second is the one the node needed. With rdf still extracting (wikipedia:
# 11 M documents), a batch ends with nothing pending past it; the rows the
# next one needs appear one rdf batch at a time, and were parsed only when fts
# came round again, while the pipeline thread waited. The synthetic run of
# scheduling-log.md (2026-11-07) shows it: 10 of 20 fts batches were the carry
# alone, written as a batch of its own.
_FTS_NEXT = (
    "SELECT rowid AS rid, * FROM documents "
    "WHERE in_scope=1 AND rdf_done=1 AND fts_done=0 AND embed_done=? AND rowid>? "
    "AND error IS NULL AND retries<? ORDER BY rowid LIMIT ?")
#: a look-ahead's rows read again, by rowid, in parts of this many (the `IN`
#: size `_RESIDUAL_SQL` sends too; plan-checked at it)
_FTS_RECHECK = "SELECT rowid AS rid, * FROM documents WHERE rowid IN ({marks})"
_FTS_RECHECK_PART = 500
#: the look-ahead of each manifest, keyed on its path (pitfall 12)
_fts_ahead = lookahead.Held()
#: set on a PIPELINE thread: the one thread that comes back for a look-ahead.
#: Elsewhere (a deposit's stage call, a tool, the main loop's rollback) the
#: stage parses and writes one batch at a time, as before.
_ahead_here = threading.local()
#: the result a row gets in a look-ahead whose row changed after its parse:
#: skipped like a failed peer, and parsed again from its new state
_CHANGED = (False, {"type": "Changed", "msg": "the row changed after its parse"})


def _fts_overlap() -> bool:
    """Whether this stage call leaves the next batch parsing behind it: on a
    pipeline thread, with a parse pool and no node-profile limit below it
    (`parallel.prefetch_allowed`: a second batch in flight beside the one
    being cut would hold twice the profile's parts), and only while the node
    runs parsing — never after a stop, and never under a mode that holds
    parsing (pitfall 16: what stops for SIGTERM stops for the mode)."""
    return (bool(config.FTS_OVERLAP) and getattr(_ahead_here, "on", False)
            and not worker_shared._stop.is_set() and not worker_shared._parse_held.is_set()
            and parallel.prefetch_allowed())


def _fts_class(r) -> int:
    """The class of a pending row in the scope index's order: 0 not yet
    embedded, 1 embedded already (a carried collection's rows)."""
    return 1 if r["embed_done"] else 0


def _fts_pending(r, kind: int = 0) -> bool:
    """Still a fresh text-index candidate of the look-ahead's class `kind`,
    in its order."""
    return (r["in_scope"] == 1 and r["rdf_done"] == 1 and r["fts_done"] == 0
            and _fts_class(r) == kind and r["error"] is None
            and int(r["retries"] or 0) < config.MAX_RETRIES)


def _fts_recheck(con, rids: list[int]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for start in range(0, len(rids), _FTS_RECHECK_PART):
        part = rids[start:start + _FTS_RECHECK_PART]
        for r in con.execute(_FTS_RECHECK.format(marks=",".join("?" * len(part))), part):
            out[int(r["rid"])] = dict(r)
    return out


#: how many batches of rows the look-ahead holds at most (computed or
#: computing, not yet taken): the batch the next round takes, and one behind
#: it whose parts fill its tail. While a batch is written the chain is
#: extended behind it, so the parent holds up to THREE batches' rows and
#: results at once (one written, two held), against #346's two: a batch is
#: tens of MB of chunk text, small beside the worker's cap, and München's
#: AFTER reads the parent's anon memory with the docs/s
_FTS_AHEAD_BATCHES = 2


def _fts_ahead_rows(want: int) -> int:
    """THE ROWS THE LOOK-AHEAD HOLDS: two batches', and never fewer than the
    pool parses at once — its children, each with a task queued behind it
    (`parallel.IN_FLIGHT_PER_CHILD`). München, 2026-11-09, normattiva-nemo's
    text index: long documents (138–185 chunks each) made the sizer take 1–2
    documents a batch (it sizes by document, and a long one costs seconds),
    so two batches ahead were 2–4 documents and ~2 of the pool's 11 children
    parsed them; the wait for those parses counted in the batch's time, which
    made the next batch as small: 1.6–2.8 docs/s, 220–390 chunks/s, against
    ~1,070 chunks/s on its short documents. With the pool's window held, the
    long documents parse side by side, the wait goes, and the sizer's batch
    grows back by itself. A collection whose batch is already the larger
    (wikipedia: hundreds of documents) is unchanged."""
    return max(_FTS_AHEAD_BATCHES * want, parallel.processes() * parallel.IN_FLIGHT_PER_CHILD)


def _fts_link(collection, rows: list, known: list, names: bool) -> lookahead.Ahead:
    """One link of the look-ahead: `rows`' parse, the ones not `known`
    computed by `parallel.fts_for_rows` on a daemon thread from now on.

    CONTROLLED (P4 of the 2026-11-21 review: an abandoned take only cancelled
    the Future, the compute went on holding the large lane, and the stage
    parsed the same rows again): the parse stops at its next part boundary
    when the link is let go of, the worker stops or its mode holds parsing
    (`parallel.controlled`, a large part's own process terminated), and it
    beats while it works within its bound, so the take waits for a large
    act's parse instead of parsing it a second time (`lookahead.Chain.take`)."""
    def parse(todo, control):
        with parallel.controlled(stop=worker_shared._AnyStop(control, worker_shared._stop, worker_shared._parse_held), beat=control.beat):
            return parallel.fts_for_rows(collection, todo, names=names)
    return lookahead.Ahead(rows, known, parse, name=f"fts-ahead-{collection.name}", controlled=True)


def _fts_enough(pairs: list, budget: int | None = None) -> bool:
    """A batch's chunk budget (`fts_sizes`; FTS_BATCH_CHUNKS without one)
    reached by what is in hand (stage_fts cuts there)."""
    cap = config.FTS_BATCH_CHUNKS if budget is None else budget
    return sum(len(v["chunks"]) for _r, (ok, v) in pairs if ok) >= cap


def _fts_extend(con, collection, chain: lookahead.Chain, want: int, names: bool) -> int:
    """The pending rows after the chain's cursor, up to its bound, added as
    links of at most `want` rows — a batch's own size, so a link is cut into
    the parts a batch always was (parallel.PARTS_PER_CHILD). A SQLite read
    on the pipeline thread, outside any transaction (`_FTS_NEXT`, the scope
    index from a rowid). Returns the rows added."""
    room = _fts_ahead_rows(want) - chain.held()
    added = 0
    while room > 0:
        n = min(room, want)
        rows = [dict(r) for r in con.execute(_FTS_NEXT, (chain.kind, chain.cursor, config.MAX_RETRIES, n))]
        if not rows:
            break
        chain.add(_fts_link(collection, rows, [None] * len(rows), names),
                  max(int(r["rid"]) for r in rows))
        added += len(rows)
        room -= len(rows)
        if len(rows) < n:
            break                           # the pending set ends here, for now
    return added


def _fts_take_ahead(con, row, collection) -> list | None:
    """The look-ahead's rows with their results, `row` first, as many links
    as a batch takes — when this round's selected row is the one it starts
    at and is unchanged; None otherwise (the look-ahead is then let go of),
    and the stage selects and parses as it always did."""
    key = str(collection.manifest_path)
    chain = _fts_ahead.get(key)
    if chain is None:
        return None
    head = chain.head()
    if row["fts_done"] or head is None or head["uid"] != row["uid"]:
        _fts_ahead.drop(key)
        return None
    # BOUNDED (§3 rule 2): ONE bound for every link the batch waits for; the
    # parse is `parallel.compute`, whose own watchdog and in-process fall-back
    # run inside it. The first link is waited for while its parse beats —
    # alive within compute's own bound (P4) — and one quiet for the bound is
    # abandoned (its parse told to stop) and parsed here, as a batch always was
    want, budget = worker_shared.fts_sizes(collection)
    taken = chain.take(want, lambda pairs: _fts_enough(pairs, budget),
                       timeout=config.PARSE_TIMEOUT_S)
    if taken is None:
        _fts_ahead.drop(key)
        return None
    current = _fts_recheck(con, [int(r["rid"]) for r, _ in taken])
    out = []
    for r, res in taken:
        now = current.get(int(r["rid"]))
        if now == r:
            out.append((r, res))
        elif now is not None and now["uid"] == r["uid"] and _fts_pending(now, chain.kind):
            out.append((now, _CHANGED))
    if not out or out[0][0]["uid"] != row["uid"] or out[0][1] is _CHANGED:
        _fts_ahead.drop(key)                # the selected row itself changed: parse it now
        return None
    ok, value = out[0][1]
    if not ok and isinstance(value, dict) and value.get("type") == "Stopped":
        # its parse was stopped (a stop or a mode since lifted): parsed now,
        # under this stage's own stop
        _fts_ahead.drop(key)
        return None
    return out


def _fts_start_ahead(con, collection, computed: list, written: set, want: int,
                     names: bool) -> None:
    """Leave the next batches parsing (see above). `computed`: this batch's
    rows with their results, in order; `written`: the uids it writes. What it
    does not write goes back to the head of the chain, its parse carried (a
    failed peer or a changed row parsed again); then the chain is extended."""
    key = str(collection.manifest_path)
    if not _fts_overlap():
        _fts_ahead.drop(key)
        return
    kinds = {_fts_class(r) for r, _ in computed}
    if any(r["rid"] is None for r, _ in computed) or len(kinds) != 1:
        # a batch across the two classes (the last rows not yet embedded and
        # the first embedded ones): the next one is selected afresh, once
        _fts_ahead.drop(key)
        return
    kind = kinds.pop()
    anchor = max(int(r["rid"]) for r, _ in computed)
    chain = _fts_ahead.get(key)
    if chain is None or chain.broken or chain.kind != kind:
        chain = lookahead.Chain(anchor, kind=kind)
        _fts_ahead.put(key, chain)
    else:
        chain.cursor = max(chain.cursor, anchor)
    left = [(r, res) for r, res in computed if r["uid"] not in written]
    if left:
        chain.prepend(_fts_link(collection, [r for r, _ in left],
                                [res if res[0] else None for _, res in left], names))
    _fts_extend(con, collection, chain, want, names)


def _fts_after_rdf(con, collection) -> None:
    """An rdf commit's rows are text-index candidates now: to the look-ahead
    at once, while the thread goes on (see above). Only where a look-ahead is
    held — after this collection's first fts batch on its pipeline thread —
    and never a round's problem: an optimisation that fails is let go of."""
    key = str(collection.manifest_path)
    chain = _fts_ahead.get(key)
    if chain is None or chain.broken:
        return
    if not _fts_overlap():
        _fts_ahead.drop(key)
        return
    try:
        _fts_extend(con, collection, chain, worker_shared.fts_sizes(collection)[0],
                    fts.names_capable(collection))
    except Exception:   # noqa: BLE001 — the next fts round selects and parses afresh
        _fts_ahead.drop(key)


def drop_fts_ahead(collection=None) -> None:
    """The look-ahead let go of: a pipeline thread's exit, and tests."""
    if collection is None:
        _fts_ahead.reset()
    else:
        _fts_ahead.drop(str(collection.manifest_path))


def stage_fts(con, row, collection) -> None:
    """Index `row`, and as many other fts-pending documents as the batch caps
    allow, through ONE tantivy commit.

    A writer costs a 64 MB allocation, a commit and a merge wait no matter
    how little was written, so one writer per document is a fixed toll on
    every document in the corpus. Batching pays it once per batch instead.

    The ORDER is what keeps invariant 2: every document is indexed, THEN the
    single commit lands (inside fts.index_books), THEN the rows are marked.
    A crash anywhere before the mark leaves those documents unmarked, and
    re-running re-indexes over the same delete-then-insert keyed on book_id —
    lossless, and truthful about what is actually done. Marking before the
    commit is the one ordering that would lose data.

    Only `row` may fail the round — or, `row` deferred, the peer that leads
    in its place (`_lead`). A peer that cannot load its chunks, or
    cannot be entity-tagged, is dropped rather than blamed on `row`: it keeps
    its pending state and records its own error when its own turn comes.

    THE NEXT BATCHES PARSE WHILE THIS ONE IS WRITTEN (on a pipeline thread
    with a pool: the look-ahead above, a chain of links). This batch's rows
    past its cut go back to the head of the chain and the rows after it are
    added, before its index commit; an rdf commit adds its rows too
    (`_fts_after_rdf`); the next round takes whole links from the head. The
    ORDER above holds per batch: this batch's marks name only this batch's
    documents, written after this batch's commit; the batches behind it have
    written nothing at all until their own turn, so a stop or a crash in
    between loses only a parse.
    """
    # LOADS AND THE TANTIVY COMMIT RUN OUTSIDE ANY SQLITE TRANSACTION
    # (CLAUDE.md: long non-DB work stays outside the transaction). Chunking
    # is pure compute — a genome chromosome takes the better part of an
    # hour — and holding BEGIN IMMEDIATE across it wedged genome-hg38's
    # manifest solid (observed live: every discovery/event/acquire write
    # "database is locked" for 68+ minutes). Invariant 2's ordering is
    # untouched: index, THEN the tantivy commit, THEN the marks — only the
    # marks are SQLite writes, so the transaction opens just before them
    # (see the BEGIN IMMEDIATE below; _execute_step commits it).
    t0 = time.monotonic()
    want, budget = worker_shared.fts_sizes(collection)
    worker_shared._prefetch_ahead(con, collection, "fts", row)
    # a collection whose records are also found by NAME (wikidata, operator
    # 2026-10-24): the same parse gives each record's names (fts.search_names)
    with_names = fts.names_capable(collection)
    # the children read refs.db to tag each document (refs.read_store): its
    # schema is made here, by the worker, before they open it
    refs.get_store()
    # (row, (ok, value)) per document, in order, `row` first: parsed while the
    # batch before was written, or here
    t_parse = time.monotonic()
    computed = _fts_take_ahead(con, row, collection)
    ahead = computed is not None
    if computed is None:
        peers = _fts_peers(con, collection, row, want - 1) if want > 1 else []
        rows = [_with_rid(con, row), *(dict(p) for p in peers)]
        # the batch's fetch/parse/chunk goes to the PARSE POOL (amendment 47):
        # one (ok, chunks) per row, in order; the selected row's failure IS the
        # round's, a peer's failure drops the peer. In the worker's rounds it
        # stops at a part boundary with the worker or its mode (P7, `_execute_step`)
        computed = list(zip(rows, parallel.fts_for_rows(collection, rows, names=with_names)))
    # THE BATCH'S TIME, SPLIT (München, 2026-11-09: normattiva-nemo's long
    # documents, batches of 1-2 at 1.6-25 s each, could not be told apart as
    # parse-bound or commit-bound from the total): the parse waited for or
    # done here, then the index commit, then the marks
    parse_s = time.monotonic() - t_parse
    names_of: dict[str, tuple | None] = {}
    entities_of: dict[str, list[str]] = {}

    def _unpack(r, value):
        names_of[r["uid"]] = value.get("names")
        entities_of[r["uid"]] = value["entities"]
        return value["chunks"]
    first_row, (ok, first) = computed[0]
    rest = computed[1:]
    deferred = None                     # the selected row, deferred (P1)
    if not ok:
        if not worker_shared._deferred_row(first) or not any(o for _r, (o, _v) in rest):
            parallel.raise_for(first)
        # THE SELECTED ROW DEFERRED (P1 of the 2026-11-21 review): it stays
        # pending, untouched, and costs itself — never its batch, which a
        # large act deferred round after round would otherwise hold back for
        # as long as the lane is busy. The first peer that answered leads, and
        # answers for the batch's failure in its place (`_lead`); the deferred
        # row goes back to the look-ahead with the rows not written
        deferred = (first_row, first)
        i = next(i for i, (_r, (o, _v)) in enumerate(rest) if o)
        first_row, (ok, first) = rest[i]
        rest = rest[i + 1:]
        worker_shared._lead.uid = first_row["uid"]
    chunks = _unpack(first_row, first)
    batch = [(first_row, chunks)]
    n_chunks = len(chunks)
    for peer, (ok, peer_value) in rest:
        # the chunk cap, and the batch's own size: what the look-ahead hands
        # over is whole links, and may hold more rows than a batch takes
        if n_chunks >= budget or len(batch) >= want:
            break
        if not ok:
            continue            # a peer never fails the round
        peer_chunks = _unpack(peer, peer_value)
        batch.append((peer, peer_chunks))
        n_chunks += len(peer_chunks)
    # THE NEXT BATCHES TO THE POOL NOW, before this one's index commit and
    # marks: the children parse them while this thread writes (a SQLite read
    # here, outside any transaction; nothing of them is written this round)
    if not row["fts_done"]:
        _fts_start_ahead(con, collection, computed, {r["uid"] for r, _ in batch}, want,
                         with_names)
    # PARSED AND NOT WRITTEN: the peers past the cut. The look-ahead carries
    # them into the next batch; where none is held they are parsed again, and
    # the line says which (2026-11-24: 240 MB parsed for a batch that wrote
    # 28, and no line had the number)
    past = sum(1 for _r, (o, _v) in computed if o) - len(batch)
    carried = _fts_ahead.get(str(collection.manifest_path)) is not None

    # the validity columns of a versioned collection (app/engines/validity.py), read
    # before the lock like every other load; `{}` for every other collection
    from app.engines import validity
    cols = validity.columns_for(con, collection, [int(r["native_id"]) for r, _ in batch])
    t_index = time.monotonic()
    fts.index_books(((r["lang"], int(r["native_id"]), ch, cols.get(int(r["native_id"])),
                      names_of.get(r["uid"]))
                     for r, ch in batch), collection)
    index_s = time.monotonic() - t_index

    # the tantivy commit landed; only the tags and marks remain — SQLite
    # writes, seconds for a batch. THIS is where the write lock begins
    # (unless a caller already opened one — direct callers in tests and
    # legacy paths wrap the whole stage; their commit covers these writes).
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    now = int(time.time())
    # the selected document first and unguarded: its failure IS the round's.
    # Its tags were computed by the child that cut it (parallel kind `fts`).
    marks = [(first_row["rid"], first_row["uid"], len(chunks), sum(c["tokens"] for c in chunks))]
    tags = {first_row["uid"]: entities_of[first_row["uid"]]}
    for peer, peer_chunks in batch[1:]:
        try:
            mark = (peer["rid"], peer["uid"], len(peer_chunks),
                    sum(c["tokens"] for c in peer_chunks))
            tag = entities_of[peer["uid"]]
        except Exception:   # noqa: BLE001 — indexed but left unmarked, so it
            continue        # simply re-runs; never poisons the selected row
        marks.append(mark)
        tags[peer["uid"]] = tag
    if cols:
        # A MARK FROM THE COLUMNS READ (V6 of the 2026-11-21 review): the
        # daily roll, or a neighbour's rdf, may have moved a row's validity
        # columns — and reset its fts_done — since they were read above for
        # its index rows. Inside this write transaction nothing moves them
        # now: a row whose columns are not the ones written is left unmarked,
        # its reset kept, and is indexed again with its new columns
        nid_of = {r["uid"]: int(r["native_id"]) for r, _ch in batch}
        moved = validity.moved_since(con, {nid_of[m[1]]: cols[nid_of[m[1]]] for m in marks
                                           if nid_of.get(m[1]) in cols})
        if moved:
            marks = [m for m in marks if nid_of.get(m[1]) not in moved]
            db.log_event(con, "info", "fts",
                         f"{len(moved)} document(s) left to index again: their validity columns moved "
                         f"while they were indexed (the daily roll, or a version recorded)")
    # the same for the issues of a title (app/engines/one_text_pass.py): one the
    # pass gave the text to, or took it from, while it was indexed stays
    # pending and is indexed for what it is now
    turned = one_text.moved_since(con, {r["uid"]: r.get("work") for r, _ch in batch})
    marks = [m for m in marks if m[1] not in turned]
    # ONE statement each for the batch (measured: scheduling-log.md,
    # 2026-11-07). Neither can fail for one row and not the others: no column
    # written is in a unique index or carries a check, and the tags are a set
    # per distinct uid — what can fail is the connection, and that fails the
    # selected row's own write as it always did. The marks first: the batch's
    # table and scope-index pages are still in the cache from its selection.
    _mark_indexed_many(con, [m for m in marks if m[0] is not None], now)
    entities.write_tags_many(con, tags)
    # these documents are embed candidates once the marks commit: a LOCAL
    # archive's demand learns them here instead of re-walking the manifest
    # (genesis._candidate_shards; "Demand is announced, not polled")
    bundle_genesis.announce(collection, [r["uid"] for r, _ in batch])
    # A document that clears fts inside a FINAL shard's id range is a
    # document the archive holds a published vector for and can no longer
    # deliver — `final` is decided from documents still UPSTREAM of fts, so
    # one that crosses fts during the pass is counted as "not waiting"
    # while never having been offered the shard. Reopening the shard is a
    # ledger write inside this same transaction, so it lands with the marks
    # that caused it or not at all (invariant 2). See
    # genesis.reopen_finals_for_range — measured 38,324 documents stranded
    # this way on pubmed.
    reopened = bundle_genesis.reopen_finals_for_range(
        con, collection, (r["native_id"] for r, _ in batch))
    # the sisters reading this index copy these marks once they commit
    # (`_execute_step`, text_index.indexed)
    worker_shared._committed.fts = [m[1] for m in marks]
    if reopened:
        db.log_event(con, "info", "genesis",
                     f"fts crossed the range of final shard(s) "
                     f"{', '.join(reopened)}: reopened for one more pass, so "
                     f"their published vectors are imported rather than recomputed")
    took = time.monotonic() - t0
    _fts_measured(collection, [len(ch) for _r, ch in batch], took)
    # "parsed ahead": this batch was parsed while the one before it was
    # written (the look-ahead) — the line says which, for the log read as a
    # time series (tools/sched_measure.sh reads only the counts before it)
    worker_shared._batch_log(con, "fts", collection,
               f"indexed {len(batch)} documents / {n_chunks} chunks in one commit ({took:.1f}s: "
               f"parse {parse_s:.1f}, index {index_s:.1f}, the rest {max(0.0, took - parse_s - index_s):.1f}"
               + (", parsed ahead)" if ahead else ")")
               + (f"; {past} more parsed, {'carried to the next batch' if carried else 'thrown away'}"
                  if past > 0 else "")
               + (f"; {deferred[0]['uid']} deferred, left pending ({str(deferred[1].get('msg', ''))[:200]})"
                  if deferred else ""),
               docs=len(batch), chunks=n_chunks, secs=took, emit=len(batch) > 1 or deferred is not None,
               waited=parse_s)
