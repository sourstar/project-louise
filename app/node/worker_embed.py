"""THE EMBED STAGE (07 §7.6, scheduling.md §2): what is embedded next — the
queue, the backfill by coverage, the re-embed after a change of space, the
lead's walk — and the stream that embeds it: chunks prepared in the pool,
answers checked against a validated run before any write (invariant 1),
vectors and the manifest's marks committed together (invariant 2)."""
from __future__ import annotations

import contextlib
import threading
from collections import Counter
import time
from app.engines import collections as collections_mod, parallel, embeddings, encoder_gate, encoder_silence, encoder_timeouts, feed_record, model_pins
from app.store import config, db, stats
from app.format import layers as layers_mod
from app.node import origin_missing, sizing, stage_progress
from app.rage import dispatch
from app.rage.dispatch import Level
from app.bundles import genesis as bundle_genesis
from app.bundles import ledger as bundle_ledger
from app.node import worker_shared
from app.node import worker_deferrals


def _load_chunks(row, collection):
    # W2, THE CUT ONCE (app/hold/chunk_text.py `take`): a document her writing
    # sister's table holds whole for this very record is taken from there —
    # no record read, no parse, no chunking — and its texts stay there (B2)
    from app.hold import chunk_text
    taken = chunk_text.take(collection, [row]).get(row["uid"])
    if taken is not None:
        return taken
    plugin = collection.plugin_instance()
    # ONE PARSE (docs/notes/one-parse.md): the fresh record where there is one
    from app.engines import parse_journal
    from app.hold import record_source
    pair = layers_mod.has_pair_layer(collection)
    # in the worker's own process, on its caller's thread: written down while
    # it runs (app/engines/parse_journal.py), and refused (ParseHeld, this document's
    # error) once it was in progress at two ends of the process
    with parse_journal.parsing(parse_journal.where_of(collection), row["uid"], "embed-chunks"):
        title, chapters, source = record_source.title_sections_and_source(collection, row, plugin, pair=pair)
        # the document's LAYER decides the chunker (amendment 41); one layer =
        # the plugin's chunker, exactly as before. Each chunk carries the record's
        # `content_hash`, written beside its vector (embeddings.SOURCE_COLUMN)
        return layers_mod.with_source(layers_mod.chunks_for_document(collection, row, chapters, title=title),
                                      source)


def _pin_begin(collection, recipe) -> str:
    """THE EMBED STAGE PINS ITS ENCODER from its first batch to its idle
    boundary (operator, 2026-10-23: "model eviction during processing shall
    be forbidden … a slow down is acceptable, breaking a processing mid way
    is not"). Counted in, so a document of several hours is never released
    under itself; `_release_idle_pins` restores it once nothing has used it
    for PIN_IDLE_S. Never raises, never waits beyond model_pins' timeouts."""
    holder = f"{model_pins.WORKER}embed {collection.name}"
    with worker_shared._pins_lock:
        entry = worker_shared._pins.setdefault(holder, [0, 0.0])
        entry[0] += 1
    try:
        model_pins.hold(getattr(recipe, "url", None), getattr(recipe, "model", None),
                        holder, collection=collection.name)
    except Exception:   # noqa: BLE001 — a pin is a safeguard, never a gate
        pass
    return holder


def _pin_end(holder: str) -> None:
    with worker_shared._pins_lock:
        entry = worker_shared._pins.get(holder)
        if entry is not None:
            entry[0] = max(0, entry[0] - 1)
            entry[1] = time.time()


def _possessed_vectors(con, collection, row, chunks) -> dict:
    """chunk_id -> vector for this document from an accepted bundle held
    here that holds the record as it is now (app/share/possession.py
    `held_vectors`): the embed stage carries them instead of asking the
    encoder. RULE 1 — Perugia, 2026-10-23: since its resume it embedded
    12,921 chunks of gutenberg that the node's predecessor bundles, held
    there as files, already carried, and published them as 145 new bundles.
    {} for a document no held bundle covers, a collection with no Codex,
    or any doubt (the encoder then embeds, as before)."""
    codex = getattr(collection, "codex", None)
    if codex is None or not chunks:
        return {}
    try:
        from app.share import possession
        root = collections_mod.louise_root() / "collections"
        # the POSSESSION OF THE RECORD'S PART alone (`possession.holding`):
        # the whole collection's index was ~680 B a uid held, 25 GiB for
        # pubmed, built on the first embed after a start and kept (the worker
        # OOM-killed every 3–6 min, 2026-11-08). FIRST whether an accepted
        # bundle holds the record: most records of most collections are held
        # by none, and then nothing more is looked up
        found = possession.holding(root, collection.name, codex, con, row["uid"], row["native_id"])
        if found is None:
            return {}
        held, part_hash = found
        if row["uid"] not in held:
            return {}
        keys = row.keys() if hasattr(row, "keys") else ()
        # the record's hash in the current snapshot, as possession judges it:
        # the manifest's column is NULL on a peer that never filled it
        # (Perugia: all 79,659 rows) — then the part's, never the whole
        # collection's (pubmed: 40 M hashes per embed thread, the worker
        # OOM-killed at 46 GB, 2026-10-30)
        content_hash = (row["content_hash"] if "content_hash" in keys else None) or part_hash
        if not content_hash:
            return {}
        return possession.held_vectors(root, collection.name, codex, con, row["uid"], content_hash,
                                       [c["id"] for c in chunks], held=held)
    except Exception:   # noqa: BLE001 — any doubt embeds
        return {}


def _holds_all(held, book_id: int, chunks) -> bool:
    """The vector table already holds every one of these chunks, text for
    text (`held`: the group's one read, `embeddings.held_chunks`): a reused
    document asks no bundle for anything — and so builds no possession index
    (pubmed's re-embedding by reuse, 2026-10-30)."""
    if held is None or not chunks:
        return False
    have = held.of(book_id)
    if len(have) < len(chunks):
        return False                    # never written, or written in part
    return all((have.get(c.get("id")) or {}).get("text") == c.get("text") for c in chunks)


def _given(con, collection, row, chunks) -> dict:
    """`upsert_book`'s `given=`, only when a held bundle gives something."""
    got = _possessed_vectors(con, collection, row, chunks)
    return {"given": got} if got else {}


def stage_embed(con, row, collection) -> None:
    chunks = _load_chunks(row, collection)
    # lock_con serializes the delete+add pair against a concurrent bundle
    # import in another process (app/bundles/writer_lock.py). Passing it here
    # is what makes the importer's lock mean anything.
    started = time.time()
    counts = embeddings.EmbedCounts()
    stats.recorder().set_in_flight(collection.name, 1)
    pin = _pin_begin(collection, collections_mod.recipe_for(collection))
    try:
        # `stop` bounds SIGTERM to one slice: a 5,335-chunk document is
        # 5.3 h of encoder time, and "finish the current unit" has to mean
        # something shorter than that (invariant 2 — smaller where a
        # document is not possible). What is written stays written.
        from app.engines import validity
        cols = validity.columns_for(con, collection, [int(row["native_id"])]).get(int(row["native_id"]))
        embeddings.upsert_book(int(row["native_id"]), row["lang"], chunks,
                               collection, lock_con=con, stop=_embed_stop,
                               reuse=embeddings.may_reuse(row), counts=counts,
                               columns=cols, **_given(con, collection, row, chunks))
        if cols:
            # a document whose every vector was kept rewrote no row: the two
            # columns follow the version table in place (app/engines/validity.py) —
            # marked synced only while they are still the ones written (V6)
            embeddings.sync_columns(int(row["native_id"]), cols, collection, lock_con=con, refuse=True)
            validity.mark_synced_if(con, row["uid"], cols)
    finally:
        stats.recorder().set_in_flight(collection.name, 0)
        _pin_end(pin)
    # Timed around the encoder call only — not around _load_chunks, and not
    # around the manifest write below — so the figure on the Stats page is
    # the endpoint's throughput and nothing else. Comparing a CPU encoder
    # with a GPU one is the whole point of measuring it. A document whose
    # every vector was kept is not encoder work, and is not recorded.
    _record_embedded(collection, started, counts)
    bundle_ledger.clear_verification(con, row["uid"])   # no longer imported provenance
    # V6 (2026-11-21): a versioned record is marked only while its columns
    # are the ones its vectors were written with, in ONE statement (no
    # transaction here): a roll or a neighbour's record that reset it
    # meanwhile keeps its reset, and the next round writes the new columns
    sql = "UPDATE documents SET embed_done=1,embed_version=?,updated_at=? WHERE uid=?"
    params: tuple = (config.EMBED_VERSION, int(time.time()), row["uid"])
    if cols:
        cond, more = validity.still(row["uid"], cols)
        sql, params = f"{sql} AND {cond}", params + more
    if not con.execute(sql, params).rowcount and cols:
        db.log_event(con, "info", "embed",
                     "left to embed again: its validity columns moved while it was embedded "
                     "(the daily roll, or a version recorded)", row["uid"])
    db.log_event(con, "info", "embed",
                 f"embedded {counts.embedded} chunks, reused {counts.reused}"
                 + (f" ({counts.crossed} from other versions)" if counts.crossed else ""), row["uid"])


def _record_embedded(collection, started: float, counts) -> None:
    """The Stats page's encoder throughput: only what reached the encoder."""
    if counts.embedded:
        stats.recorder().record_embed(
            collection.name, seconds=time.time() - started, docs=1,
            chunks=counts.embedded, chars=counts.chars)


# The lazy queue's eligibility predicate and its cleanup, shared by every
# selector that serves the queue (_next_book, _next_embed, _embed_candidates)
# so the three cannot drift apart — they carried three copies, and the
# missing filters below were missing from all three.
#
# `error IS NULL AND retries<?` is here for the same reason the rdf and fts
# selections have it: a queued document that CANNOT be embedded was
# otherwise re-picked every round forever, and because the queue is consulted
# before rdf/fts, one such document starves the whole collection.
# CROSS JOIN is load-bearing: it pins the join order to queue -> documents
# (SQLite treats CROSS JOIN as "do not reorder"). With a plain JOIN the
# planner inverted it — SEARCH documents (in_scope, rdf_done) probing the
# queue per row — which scans every rdf-done document to serve a queue
# that is usually EMPTY. Measured live on pubmed: 4.9 s per call at 3.6M
# rdf-done rows, paid at the top of EVERY _next_book, and growing with
# rdf progress — this one query was the pipeline's ~10x brake. Queue-first
# is one tiny scan (the lazy queue holds at most a few hundred rows) plus
# one uid probe per row.
_QUEUE_ELIGIBLE = """
    SELECT d.* FROM embed_queue q CROSS JOIN documents d ON d.uid=q.uid
    WHERE d.in_scope=1 AND d.rdf_done=1 AND d.error IS NULL AND d.retries<?
      AND (d.embed_done=0 OR (d.embed_done=1 AND d.embed_version < ?))
    ORDER BY q.priority DESC, q.ts LIMIT ?"""

# NOT EXISTS, never `uid NOT IN (SELECT ...)`: the IN form materialises EVERY
# not-yet-embedded uid as a list in order to test a handful of queue rows.
# Measured live on pubmed (33.4M documents, 17 queue rows): 22.3s to delete
# ZERO. This form is one index probe per queue row. It also retires rows the
# selection above can no longer serve, so an errored or retry-exhausted
# document does not sit in the queue forever.
_QUEUE_CLEANUP = (
    "DELETE FROM embed_queue WHERE NOT EXISTS ("
    " SELECT 1 FROM documents d WHERE d.uid=embed_queue.uid"
    "  AND d.embed_done=0 AND d.error IS NULL AND d.retries<?)")

_FTS_REINDEX_WINDOWED = (
    "SELECT * FROM documents WHERE rowid>? AND rowid<=? "
    "AND +in_scope=1 AND +rdf_done=1 AND +fts_done=1 "
    "AND error IS NULL AND retries<? AND (fts_version<? OR entity_version<?) LIMIT 1")


def reset_reindex_cursors() -> None:
    worker_shared._reindex_cursor.clear()


def _next_reindex(con, collection):
    """One window of the version-driven re-index walk, or None."""
    key = worker_shared._reindex_key(con, collection)
    versions = (config.FTS_VERSION, config.ENTITY_VERSION)
    state = worker_shared._reindex_cursor.get(key)
    if state is None or state[:2] != versions:
        top = con.execute("SELECT MAX(rowid) FROM documents").fetchone()[0] or 0
        state = (*versions, 0, int(top), False)
    if state[4]:
        return None                      # nothing to re-index at these versions
    start = state[2]
    # The window is a rowid RANGE, and what it costs depends on how many
    # rows it happens to hold — not on its width, so there is no rate to
    # size it from. It is adjusted from the last probe instead
    # (app/node/sizing.py `note_window`). Measured live at 498 ms on pubmed with
    # a fixed 200k window, on a query that runs every round of a
    # caught-up collection.
    width = sizing.sizer().window(key, default=worker_shared._REINDEX_WINDOW,
                                  lo=worker_shared._REINDEX_WINDOW_MIN, hi=worker_shared._REINDEX_WINDOW_MAX)
    end = min(start + width, state[3])
    probe = time.monotonic()
    row = con.execute(_FTS_REINDEX_WINDOWED,
                      (start, end, config.MAX_RETRIES, *versions)).fetchone()
    sizing.sizer().note_window(
        key, seconds=time.monotonic() - probe,
        target_s=config.REINDEX_PROBE_TARGET_S, default=worker_shared._REINDEX_WINDOW,
        lo=worker_shared._REINDEX_WINDOW_MIN, hi=worker_shared._REINDEX_WINDOW_MAX)
    if row is not None:
        # stay in this window: the batch takes its peers from it, and the
        # next round re-enters here until the window is clean
        worker_shared._reindex_cursor[key] = (*versions, start, state[3], False)
        return row
    done = end >= state[3]
    worker_shared._reindex_cursor[key] = (*versions, end, state[3], done)
    return None


# The inter-phase queue BELOW fts: documents that have cleared the index
# and are waiting for a vector. Bounded by the same LIMIT trick as
# _FTS_BACKLOG — the question is "are there at least N", never "how many".
_EMBED_BACKLOG = (
    "SELECT COUNT(*) FROM (SELECT 1 FROM documents WHERE in_scope=1 AND rdf_done=1 "
    "AND fts_done=1 AND embed_done=0 AND error IS NULL AND retries<? LIMIT ?)")

# Bounded on purpose: the inner LIMIT stops the count at one batch, so this
# never walks a 33M-row backlog to answer "is there a batch yet".
_FTS_BACKLOG = (
    "SELECT COUNT(*) FROM (SELECT 1 FROM documents WHERE in_scope=1 AND rdf_done=1 "
    "AND fts_done=0 AND error IS NULL AND retries<? LIMIT ?)")

_PHASE_POLL_S = 2.0
_phase_seen: dict[str, tuple[float, bool]] = {}


def reset_phase_memo() -> None:
    _phase_seen.clear()


def _archive_yields(con, collection) -> bool:
    """Should the archive pass stand aside and let fts have the thread?

    THE PHASE CONTROLLER (docs/notes/scheduling.md §10, A2 and A4). A collection's
    stages share one thread, so whichever holds it decides what every stage
    downstream gets to do. An archive pass holds it for up to
    GENESIS_PASS_BUDGET_S — 300 s — and during that time no document
    reaches `fts_done`, so nothing new becomes embeddable and the encoder
    runs dry. That is exactly the burstiness A4 is about: 1,900 embeds/s
    during a pass, zero during the parse phases.

    The rule is deliberately one-directional and cheap: **if the encoder's
    queue is below its low watermark and fts has work ready, fts goes
    first.** Nothing else is inferred, and it cannot rob the archive of its
    thread in the long run, because genesis imports vectors ONLY for
    documents with `fts_done=1` — fts is the archive's upstream as well as
    the encoder's. Running fts is never wasted work for either of them,
    which is what makes this safe without modelling who needs what.
    """
    if config.PHASE_EMBED_LOW <= 0 or worker_shared._reads_shared(collection):
        return False                 # a reader's writer indexes: nothing here to yield to
    ready = con.execute(_FTS_BACKLOG, (config.MAX_RETRIES, 1)).fetchone()[0]
    if not ready:
        return False                 # nothing to feed it with; let the archive run
    # MEASURED on the node (pubmed 40M, wikivec 22M): this count costs
    # 46.9 ms cold and 3.5 ms warm, because `error IS NULL AND retries<?`
    # are not in idx_documents_scope (in_scope, rdf_done, fts_done,
    # embed_done) and so cost one table lookup per row counted.
    #
    # Dropping those two filters makes it a COVERING index scan at 0.1 ms —
    # 470x cheaper — and that is the WRONG trade, which is worth writing
    # down because the plan output makes it look free. Errored documents
    # would then count as "waiting for a vector", inflating the queue, and
    # an inflated queue is the one direction that hurts: the archive keeps
    # the thread while the encoder actually starves. Undercounting merely
    # delays the archive by one fts batch, and that batch is never wasted.
    #
    # So: keep the exact count, and bound what it can cost by asking it at
    # most every PHASE_POLL_S. The queue moves far more slowly than that.
    key = str(getattr(con, "collection_name", "") or id(con))
    now = time.monotonic()
    seen = _phase_seen.get(key)
    if seen is not None and now - seen[0] < _PHASE_POLL_S:
        return seen[1]
    waiting = con.execute(
        _EMBED_BACKLOG, (config.MAX_RETRIES, config.PHASE_EMBED_LOW)).fetchone()[0]
    verdict = waiting < config.PHASE_EMBED_LOW
    _phase_seen[key] = (now, verdict)
    return verdict


# ---- amendment 38: coverage-aware dense backfill ---------------------------
# Under "all" the local encoder takes only what a declared archive CANNOT
# cover: documents outside every non-final shard's id range. The selection
# walks the scope index in rowid order (its own order — no ORDER BY over
# the candidate set, which sorted millions of rows per round) from a
# per-collection CURSOR kept in memory, keyed on the manifest PATH, so a
# round never re-walks the covered prefix (8M rows on pubmed). The cursor
# expires after a short TTL (one index pass) and resets when a shard goes
# final (the covered ranges change): the documents in that range the archive
# did not cover sit BELOW the cursor and are now the encoder's. Without an
# archive the NEW walk has no cursor — a document that clears fts must be
# embeddable in the same round, and its index prefix ends on the candidates
# themselves. The VERSION walk is windowed either way: its prefix ends at
# embed_done=1 and matches every embedded document (2026-09-22).
_BACKFILL_SQL = (
    "SELECT rowid AS rid, * FROM documents WHERE in_scope=1 AND rdf_done=1 "
    "AND fts_done=1 AND embed_done=0 AND error IS NULL AND retries<? AND rowid>? "
    "{covered} ORDER BY rowid LIMIT ?")

# The same two selections over ONE rowid window, for the cursor walk. The
# `+` keeps the planner on the rowid range instead of the scope index: the
# window is what bounds the call, and a scope-index walk from the cursor has
# no end short of the table's (the `_FTS_REINDEX_WINDOWED` rule).
#: THE NEW WALK'S WINDOW READS THE CANDIDATES, not the rows (2026-10-30). All
#: four scope columns are equalities here, so SQLite seeks the scope index on
#: (1,1,1,0) AND the rowid range (its implicit tail): a window costs what it
#: holds of candidates. Forced onto the primary key like the version walk
#: below (whose prefix is every embedded document), each window read all its
#: rows: wikipedia's first sweep after a restart crossed 34 M rowids of its
#: covered, embedded layer 1 at ~33 k rowids/s — ~17 minutes before the
#: encoder saw one of the 18.8 M dump-layer documents behind them (München).
_BACKFILL_WINDOWED = (
    "SELECT rowid AS rid, * FROM documents WHERE rowid>? AND rowid<=? "
    "AND in_scope=1 AND rdf_done=1 AND fts_done=1 AND embed_done=0 "
    "AND error IS NULL AND retries<? {covered} ORDER BY rowid LIMIT ?")
_REEMBED_WINDOWED = (
    "SELECT rowid AS rid, * FROM documents WHERE rowid>? AND rowid<=? "
    "AND +in_scope=1 AND +rdf_done=1 AND +fts_done=1 AND +embed_done=1 "
    "AND embed_version<? AND error IS NULL AND retries<? ORDER BY rowid LIMIT ?")
_BACKFILL_WINDOW = 200_000       # the starting width; sizing.py adjusts it
_BACKFILL_CURSOR_TTL_S = 120
#: …but a VERSION sweep that found nothing waits far longer before the next.
#: A re-embed candidate is a document whose vector is older than the encoder's
#: version, and one can appear in only two ways: a version bump, which is a
#: code change and so a worker restart — and a restart clears these cursors
#: outright — or an import of older vectors, which moves the coverage epoch
#: and clears them too. Polling for it every two minutes is therefore a sweep
#: of the whole corpus that CANNOT find anything: 58 s of CPU per sweep on
#: pubmed's 40M, about a tenth of a core for ever, after the windowing above
#: had already cut it from a whole one (the node, 2026-09-22).
#: Nothing an OPERATOR asks for waits on this: every re-embed they can
#: request — `api.reindex`, a scope change — sets
#: `embed_done=0`, and that is the new walk's business, at its short wait.
_REEMBED_IDLE_TTL_S = 3600


def _idle_ttl(kind: str) -> float:
    """How long a sweep that found NOTHING waits before the next one. The new
    walk keeps the short wait — a document that clears fts below the cursor is
    work waiting on it."""
    return _REEMBED_IDLE_TTL_S if kind == "ver" else _BACKFILL_CURSOR_TTL_S
# (path, kind) -> (epoch, cursor rowid, sweep's top rowid, found in this
# sweep, idle since) — `idle since` is set when a whole sweep found nothing
_backfill_cursor: dict[tuple[str, str], tuple[int, int, int, bool, float | None]] = {}
_backfill_cursor_lock = threading.Lock()


def _covered_ranges(con, collection) -> list[tuple[int, int]]:
    """Merged id ranges of the archive's shards that are not final — what
    the archive can still deliver, so the local encoder skips them. A
    REJECTED archive covers nothing (it is not this function)."""
    if collection is None or not collection.genesis_archive:
        return []
    archive = bundle_genesis.ARCHIVES.get(collection.genesis_archive)
    if archive is None or not archive.ids_per_shard:
        return []
    rows = con.execute("SELECT shard, state, proven_at, docs FROM genesis_imports "
                       "WHERE archive=?", (archive.archive_id,)).fetchall()
    if bundle_genesis.archive_stopped(rows):
        return []           # nothing proven, something rejected: not this function
    if archive.local:
        # A LOCAL archive (wikipedia's layer 1): its shards are FILES and
        # never go final, so its declared range stays the archive's, and
        # what a read cannot cover — a straddler, a rejected file's
        # documents, text that would not load — reaches the encoder by uid
        # (`_backfill_rows`, `genesis.residual_uids`)
        return bundle_genesis.declared_spans(archive)
    # a final shard delivered all it can; a rejected one (under a proven
    # archive) never will — both release their range to the encoder
    done = {r["shard"] for r in rows if r["state"] in ("final", "rejected")}
    return bundle_genesis.declared_spans(archive, exclude=done)


def _kept_window(con, sql: str, start: int, end: int, params: tuple, n: int, keep) -> list:
    """One rowid window of `sql`, paged until `n` rows pass `keep` or the
    window is exhausted. A window whose candidates are ALL left to another
    peer returns nothing, so `_cursor_page` moves past it — never the same
    skipped head every round (`"did work" is not "made progress"`)."""
    out: list = []
    lo = start
    while len(out) < n:
        rows = con.execute(sql, (lo, end, *params, n)).fetchall()
        if not rows:
            break
        out += [r for r in rows if keep(r)]
        lo = int(rows[-1]["rid"])
        if len(rows) < n:
            break
    return out[:n]


#: manifest path -> (cursor rowid, found in this sweep, idle since) — the walk
#: over the candidates when some are another peer's (`_lead_walk`)
_lead_cursor: dict[str, tuple[int, bool, float | None]] = {}
_lead_cursor_lock = threading.Lock()
#: rows read per step of `_lead_walk`
_LEAD_PAGE = 512


def _lead_walk(con, key: str, limit: int, keep, deadline: float, on_end=None) -> list:
    """The new walk when some candidates are another peer's (04 §4.5): ON
    THE SCOPE INDEX, by rowid from a cursor — the plain walk's prefix
    (in_scope, rdf_done, fts_done, embed_done=0) with `rowid>?`, so a sweep
    reads the CANDIDATES, skipped ones included, and never the rest of the
    table (review of 45535ea: a rowid-window walk would read every row per
    sweep — the 2026-09-19 pubmed regression at 30M rows).

    The cursor resumes from the first row kept (a deferred one is selected
    again); a sweep that reaches the end having found work restarts at once
    from the top (documents below the cursor may have become candidates);
    one that found nothing waits `_BACKFILL_CURSOR_TTL_S` from its end. A
    call stops at `deadline` and the sweep carries on at the next. `on_end`
    is told each time a sweep reaches the end of the candidates (the p2p job
    batch drains the parts it found nothing in, `leading.sweep_ended`)."""
    sql = _BACKFILL_SQL.format(covered="")
    with _lead_cursor_lock:
        pos, found, idle = _lead_cursor.get(key, (-1, False, None))
    if idle is not None:
        if time.time() - idle < _BACKFILL_CURSOR_TTL_S:
            return []
        pos, found, idle = -1, False, None
    out: list = []
    restarted = False
    state = (pos, found, None)
    while True:
        rows = con.execute(sql, (config.MAX_RETRIES, pos, max(_LEAD_PAGE, limit))).fetchall()
        for r in rows:
            if keep(r):
                out.append(r)
                if len(out) >= limit:
                    break
        # a page with a few kept rows does not end the call: the round is
        # filled to `limit` (operator, 2026-12-18: "no idle slowdowns"; one
        # kept row in a page of 512 gave the card ONE document a round)
        if out and (len(out) >= limit or not rows or time.monotonic() >= deadline):
            state = (int(out[0]["rid"]) - 1, True, None)
            break
        if not rows:                               # the end of the candidates
            if on_end is not None:
                on_end()
            if found and not restarted:
                pos, found, restarted = -1, False, True
                continue
            state = (-1, False, time.time())
            break
        pos = int(rows[-1]["rid"])
        if time.monotonic() >= deadline:
            state = (pos, found, None)
            break
    with _lead_cursor_lock:
        _lead_cursor[key] = state
    return out[:limit]


def _backfill_rows(con, collection, limit: int, mode: str | None = None) -> list:
    """Dense backfill candidates under "all" and "p2p": new documents first,
    then version-driven re-embeds — both cursor-paged when an archive is
    declared, both walked from the start otherwise.

    Under "p2p" a shared collection's open parts that ANOTHER live peer leads
    (04 §4.5) are left to it (`share.leading`), in both walks: their documents are not
    candidates here, and the new walk then goes along the scope index from a
    cursor (`_lead_walk`), so a skipped head never blocks it and a sweep
    costs the candidates, never the table. No peer, no lead elsewhere:
    exactly as before."""
    ranges = _covered_ranges(con, collection)
    key = str(collection.manifest_path) if collection is not None else ""
    if collection is not None:
        worker_shared._remember_label(key, collection.name)
    from app.share import leading
    # the partition is `embed = "p2p"`'s ("all p2p", 07 §7.8); under `all`
    # ("all local") this node embeds every part itself, whoever leads it
    if mode is None:
        mode = db.get_scope(con).get("embed_mode")
    # A FROZEN collection takes no bundle in, so a part it left to a leader
    # would never get vectors here: it embeds every pending part itself, as
    # under `all`, and leads none (04 §4.5, amended 2026-11-07)
    skip = leading.skip_test(collection, con) \
        if collection is not None and mode == "p2p" and not worker_shared._is_frozen(collection.name) else None
    keep = None if skip is None else (lambda r: not skip(r))
    if not ranges:
        if keep is None:
            # THE NEW WALK STAYS UNBOUNDED, and must: its index prefix
            # (in_scope, rdf_done, fts_done, embed_done=0) IS the candidate set,
            # so it lands on the first candidate or on nothing, and a document
            # that clears fts has to be embeddable in the same round.
            rows = con.execute(_BACKFILL_SQL.format(covered=""),
                               (config.MAX_RETRIES, -1, limit)).fetchall()
        else:
            rows = _lead_walk(con, key, limit, keep,
                              time.monotonic() + config.BACKFILL_WALK_BUDGET_S,
                              on_end=lambda: leading.sweep_ended(collection))
            if not rows:
                # 04 §4.5 (2026-10-20): nothing left among the parts at this
                # rank — the bounty list has no leader, so the next rank's
                # parts are this peer's at the next round; never idle while
                # open parts remain; the batch drained here, the next one is
                # walked at once (no `_BACKFILL_CURSOR_TTL_S` idle in between)
                if leading.next_batch(collection):
                    with _lead_cursor_lock:
                        _lead_cursor.pop(key, None)
            if len(rows) < limit:
                # NO IDLE WHILE A CANDIDATE EXISTS (operator, 2026-12-18: "in
                # p2p embedding there must be no idle slowdowns due to not
                # having a job ready"; "The performance of local vs p2p
                # embedding must be the same"): the round is filled from the
                # head of the candidates, another peer's parts included — this
                # peer's batch first, then what would otherwise leave the card
                # waiting; a part embedded twice costs less than an idle card,
                # and the first bundle accepted closes it
                taken = {r["uid"] for r in rows}
                head = con.execute(_BACKFILL_SQL.format(covered=""),
                                   (config.MAX_RETRIES, -1, limit + len(taken))).fetchall()
                rows = list(rows) + [r for r in head if r["uid"] not in taken][:limit - len(rows)]
        # THE VERSION WALK IS WINDOWED HERE TOO. Its prefix ends at
        # embed_done=1, which is EVERY embedded document, and `embed_version`
        # is then tested row by row — so with no archive this read the whole
        # scope index for nothing: 57.8 s per call on pubmed's 40M, again and
        # again, one core of the worker for as long as the collection was set
        # to embed "all" (the node, 2026-09-22). A re-embed is never urgent —
        # the document already has a vector — so it may wait for the sweep,
        # which is exactly what the archive branch below already does.
        if len(rows) < limit:
            ver_sql = _REEMBED_WINDOWED
            rows += _cursor_page(
                con, key, "ver",
                lambda start, end, n: _window_page(
                    con, ver_sql, start, end, (config.EMBED_VERSION, config.MAX_RETRIES), n, keep),
                limit - len(rows),
                time.monotonic() + config.BACKFILL_WALK_BUDGET_S)
        return rows
    spans_sql, params = bundle_genesis.in_spans_sql(ranges)
    new_sql = _BACKFILL_WINDOWED.format(covered="AND NOT " + spans_sql)
    # ONE budget for the whole call, both walks: a call that finds nothing
    # must cost a bounded slice of the encoder's turn, never a sweep
    deadline = time.monotonic() + config.BACKFILL_WALK_BUDGET_S
    coverage = tuple(tuple(r) for r in ranges)
    rows = _cursor_page(
        con, key, "new",
        lambda start, end, n: _window_page(con, new_sql, start, end,
                                           (config.MAX_RETRIES, *params), n, keep),
        limit, deadline, coverage)
    if len(rows) < limit:
        archive = bundle_genesis.ARCHIVES.get(collection.genesis_archive or "")
        if archive is not None and archive.local:
            rows += _residual_rows(con, collection, limit - len(rows),
                                   {r["uid"] for r in rows})
    if len(rows) < limit:
        ver_sql = _REEMBED_WINDOWED
        rows += _cursor_page(
            con, key, "ver",
            lambda start, end, n: _window_page(
                con, ver_sql, start, end, (config.EMBED_VERSION, config.MAX_RETRIES), n, keep),
            limit - len(rows), deadline, coverage)
    if not rows and keep is not None:
        leading.next_batch(collection)        # as above, the archive-bounded walk
    return rows


def _window_page(con, sql: str, start: int, end: int, params: tuple, n: int, keep) -> list:
    """One rowid window of a windowed walk: as it was with no filter, paged
    through `_kept_window` when some candidates are another peer's."""
    if keep is None:
        return con.execute(sql, (start, end, *params, n)).fetchall()
    return _kept_window(con, sql, start, end, params, n, keep)


#: a LOCAL archive's residuals, by primary key: bounded by the residual set
#: (a straddler per shard boundary, the odd unloadable text), never a walk.
#: THE SCOPE'S COLUMNS CARRY A UNARY PLUS, as the windowed walks' do (pitfall
#: 20; this is its sibling, found 2026-12-19 by counting instructions): with
#: no `sqlite_stat1`, from about 50 uids up SQLite prefers
#: idx_documents_scope's four equalities to the primary key, and reads EVERY
#: document waiting for embedding to find the residuals among them — for the
#: 500 uids this sends, 322,044 instructions beside 30,003 waiting documents
#: and four times that beside four times as many; 28,016 with the plus,
#: whatever waits, the rows the same.
_RESIDUAL_SQL = ("SELECT rowid AS rid, * FROM documents WHERE uid IN ({marks}) "
                 "AND +in_scope=1 AND +rdf_done=1 AND +fts_done=1 AND +embed_done=0 "
                 "AND error IS NULL AND retries<?")
#: the uids of one statement
_RESIDUAL_PART = 500


def _residual_rows(con, collection, limit: int, seen: set) -> list:
    """The documents inside a local archive's declared range that its reads
    could not cover (`genesis.residual_uids`) — the only ones there the
    local encoder may embed (amendment 11)."""
    uids = [u for u in bundle_genesis.residual_uids(collection) if u not in seen]
    out: list = []
    stale: list[str] = []
    for i in range(0, len(uids), _RESIDUAL_PART):
        part = uids[i:i + _RESIDUAL_PART]
        got = con.execute(_RESIDUAL_SQL.format(marks=",".join("?" * len(part))),
                          (*part, config.MAX_RETRIES)).fetchall()
        eligible = {r["uid"] for r in got}
        stale += [u for u in part if u not in eligible]
        out += got
        if len(out) >= limit:
            break
    # a residual no longer eligible is asked for no more
    bundle_genesis.forget_residuals(collection, stale)
    return out[:limit]


def _cursor_page(con, key: str, kind: str, query, limit: int, deadline: float,
                 coverage: tuple = ()) -> list:
    """One bounded step of the backfill walk: rowid windows from the
    cursor, until a window holds candidates, the sweep reaches the rowid it
    started at the top of, or `deadline` passes — whichever is first.

    WHY WINDOWS. Measured live on pubmed (40M rows, 2026-09-19): one call
    that found nothing took 153 s cold and 105 s "warm", every call. The
    walk went to the end of the table in ONE query, and the cursor's age was
    stamped BEFORE that query, so a 105 s walk against a 120 s TTL left a
    cursor already expired when it was stored — every call re-walked all 40M
    rows. Its turns on the encoder rotation cost 250 s in ten minutes for
    zero documents, and the serial main loop idled the other encoders
    through all of it. Now a call costs at most BACKFILL_WALK_BUDGET_S, and
    the sweep carries on at the next call from where this one stopped.

    A sweep that FOUND NOTHING waits _BACKFILL_CURSOR_TTL_S from its END
    before the next one starts, since nothing below it can have become
    eligible faster than that matters. A sweep that found rows restarts at
    once, because documents below the cursor may have become eligible while
    it walked.

    THE SWEEP RESTARTS WHEN THE COVERAGE CHANGES, not when the process-wide
    coverage epoch moves (`coverage`: the archive's covered ranges the walk
    filters by). A shard going final releases documents below the cursor,
    and only that is a reason to start over. The epoch moved at every
    shard of every archive going final or applied, about once a minute while
    wikipedia's layer 1 imported, and each time the sweep began again at
    rowid 0, among 22 M rows its own local archive covers (whose declared
    spans never change) — so it never reached the dump layer behind them:
    18.8 M documents ready for the encoder, the producer asleep (München,
    2026-10-30).
    """
    epoch = coverage
    with _backfill_cursor_lock:
        cur = _backfill_cursor.get((key, kind))

    def fresh():
        top = int(con.execute("SELECT COALESCE(MAX(rowid), -1) FROM documents").fetchone()[0])
        return (epoch, -1, top, False, None)

    if cur is None or cur[0] != epoch:
        cur = fresh()
    elif cur[4] is not None:
        if time.time() - cur[4] < _idle_ttl(kind):
            return []               # the last sweep found nothing: not yet
        cur = fresh()
    _, pos, top, found, _ = cur
    wkey = f"{key}|backfill-{kind}"
    name = worker_shared._sizing_names.get(key)
    if name:
        worker_shared._remember_label(wkey, f"backfill ({kind}) {name}")
    rows: list = []
    restarted = False
    while True:
        if pos >= top:
            if rows:
                cur = (epoch, int(rows[-1]["rid"]), top, True, None)
                break
            if found and not restarted:
                # this sweep found work: start the next one now, from the
                # beginning, for what became eligible below the cursor
                _, pos, top, found, _ = fresh()
                restarted = True
                continue
            cur = (epoch, pos, top, found, None if found else time.time())
            break
        width = sizing.sizer().window(wkey, default=_BACKFILL_WINDOW,
                                      lo=worker_shared._REINDEX_WINDOW_MIN, hi=worker_shared._REINDEX_WINDOW_MAX)
        end = min(pos + width, top)
        probe = time.monotonic()
        got = query(pos, end, limit - len(rows))
        sizing.sizer().note_window(
            wkey, seconds=time.monotonic() - probe,
            target_s=config.REINDEX_PROBE_TARGET_S, default=_BACKFILL_WINDOW,
            lo=worker_shared._REINDEX_WINDOW_MIN, hi=worker_shared._REINDEX_WINDOW_MAX)
        # THE CALL FILLS ITS LIMIT ACROSS WINDOWS, within its budget. It
        # stopped at the first window holding a candidate: where candidates
        # are sparse (wikipedia's archive layer) each call brought ONE
        # document, and the 18.8 M of the dump layer behind them waited —
        # one embed batch of one document every few minutes (München,
        # 2026-10-30). The next call resumes AFTER the last row returned; a
        # document deferred meanwhile comes back with the next sweep.
        rows += got
        if got and len(rows) >= limit:
            cur = (epoch, int(rows[-1]["rid"]), top, True, None)
            break
        pos = end                       # the window gave all it had: fewer than asked
        if time.monotonic() >= deadline and pos < top:
            cur = (epoch, int(rows[-1]["rid"]), top, True, None) if rows else (epoch, pos, top, found, None)
            break
    with _backfill_cursor_lock:
        _backfill_cursor[(key, kind)] = cur
    return rows


def reset_backfill_cursors() -> None:
    with _backfill_cursor_lock:
        _backfill_cursor.clear()
    with _lead_cursor_lock:
        _lead_cursor.clear()


def _next_book(con, scope, embed_allowed=True, collection=None):
    # THE ROUND IS GATED, not only the scan. rdf/fts/embed ran over
    # whatever was already in the manifest with no licence check, so a
    # withheld collection still got indexed and embedded and "withheld"
    # meant only "scan withheld, everything else proceeds". Invariant 9
    # gates the USE. `_license_allows` keeps its own once-an-hour log, so
    # asking every round does not become per-round spam.
    if collection is not None and not worker_shared._license_allows(con, collection, "indexing"):
        return None, None
    # 1. priority embeds (lazy queue), regardless of backfill mode
    if embed_allowed and scope["embed_mode"] in collections_mod.EMBEDDING_MODES:
        r = con.execute(_QUEUE_ELIGIBLE,
                        (config.MAX_RETRIES, config.EMBED_VERSION, 1)).fetchone()
        if r:
            return "embed", r
        con.execute(_QUEUE_CLEANUP, (config.MAX_RETRIES,))
    # 2/3. rdf and fts INTERLEAVE, one document at a time.
    #
    # This module's contract is "stage order PER DOCUMENT: rdf -> fts ->
    # embed", but selecting rdf first made that order GLOBAL: every document
    # in the collection finished rdf before any document reached fts. On a
    # large corpus that is indistinguishable from fts never running — live,
    # wikivec sat at rdf 172,538 of 8,495,470 with fts exactly 0 — and
    # everything downstream of an fts commit waits for the whole corpus
    # instead of for one document. That includes genesis, which imports
    # published vectors only for documents with fts_done=1, so a collection
    # whose vectors need no encoder at all still could not use them.
    #
    # They interleave a BATCH at a time, not a document at a time. fts commits
    # one tantivy writer for up to FTS_BATCH_DOCS documents (see stage_fts),
    # so taking fts the instant a single document is ready would pay the full
    # writer cost per document and batching would never happen. Instead rdf
    # runs ahead until a batch is worth committing, then fts takes it.
    #
    # fts therefore lags rdf by at most one batch — against the whole corpus
    # under the old stage-global ordering. With FTS_BATCH_DOCS=1 this degrades
    # exactly to one-for-one alternation.
    # A SISTER READING A SHARED TEXT INDEX selects no fts work: its writer
    # indexes, and `_fts_copy_round` copies the marks as it does
    # (app/hold/text_index.py). Its documents waiting on the writer are deferred,
    # never re-selected round after round.
    reader = worker_shared._reads_shared(collection)
    fts_row = None if reader else con.execute(worker_shared._FTS_FRESH, (config.MAX_RETRIES,)).fetchone()
    if fts_row is not None:
        # the watermark is what fts will ACTUALLY take (app/node/sizing.py), not
        # the configured count: sized batches would otherwise wait for a
        # watermark of 200 and then commit 4,000
        want = (worker_shared.fts_sizes(collection)[0]
                if collection is not None else config.FTS_BATCH_DOCS)
        ready = con.execute(
            _FTS_BACKLOG, (config.MAX_RETRIES, want)).fetchone()[0]
        if ready >= want:
            return "fts", fts_row
    # A SISTER THAT COPIES HER WRITER'S PARSE selects no rdf work either
    # (`worker_rdf.copy_round`; operator, 2026-12-20: one parse per corpus)
    # — but for what NO sister holds in the same version, hers to parse once
    # (`text_index.parse_split`: sisters are not aligned)
    if worker_shared._copies_parse(collection):
        from app.hold import text_index
        own = text_index.own_parse_rows(con, collection, 1, config.MAX_RETRIES)
        text_index.own_parse_unget(collection, own)     # a selection only: parsed, it leaves by itself
        r = own[0] if own else None
    else:
        r = con.execute(worker_shared._RDF_PENDING, (config.MAX_RETRIES,)).fetchone()
    if r:
        return "rdf", r
    # rdf is exhausted, so drain whatever the tail holds even if it is short
    # of a full batch — otherwise the last documents of a corpus never index.
    if fts_row is not None:
        return "fts", fts_row
    # Version-driven RE-indexing (FTS_VERSION / ENTITY_VERSION, each able to
    # force a re-run independently) comes last on purpose: a bump makes every
    # document a candidate at once, and taking those ahead of rdf would stall
    # ingestion of new documents for the length of a full re-index. It is
    # also the one selection here that cannot use the fts_done column, so
    # keeping it last means it is only reached on a caught-up collection.
    r = None if reader else _next_reindex(con, collection)
    if r:
        return "fts", r
    # 4. dense backfill only under all / p2p — coverage-aware (amendment 38):
    # what a declared archive can still deliver is not the encoder's
    if embed_allowed and scope["embed_mode"] in collections_mod.BACKFILL_MODES:
        rows = _backfill_rows(con, collection, 1, mode=scope["embed_mode"])
        if rows:
            return "embed", rows[0]
    return None, None


def _next_embed(con, scope, collection=None):
    """Embed-stage selection ONLY — the main loop's share of the pipeline
    when per-collection threads own rdf/fts. Exactly _next_book's parts 1
    (lazy queue) and 4 (backfill under 'all'), so the two selectors can
    never claim the same document: a document is embed-eligible only after
    its fts commit, and a pipeline thread never touches it again after that."""
    if scope["embed_mode"] not in collections_mod.EMBEDDING_MODES:
        return None, None
    # INVARIANT 9 GATES EMBEDDING TOO — it is use of the corpus. _next_book
    # gates its round; this selector, which the main loop uses whenever
    # pipeline threads own rdf/fts, did not, so an unacknowledged yellow or
    # red collection's documents past fts were still embedded (found by the
    # review of `louise node health`, 2026-09-13).
    if collection is not None and not worker_shared._license_allows(con, collection, "embedding"):
        return None, None
    r = con.execute(_QUEUE_ELIGIBLE,
                    (config.MAX_RETRIES, config.EMBED_VERSION, 1)).fetchone()
    if r:
        return "embed", r
    con.execute(_QUEUE_CLEANUP, (config.MAX_RETRIES,))
    if scope["embed_mode"] in collections_mod.BACKFILL_MODES:
        rows = _backfill_rows(con, collection, 1, mode=scope["embed_mode"])
        if rows:
            return "embed", rows[0]
    return None, None


def _embed_candidates(con, scope, limit: int, collection=None):
    """Up to `limit` embed-stage candidates, queue priority first — the same
    two selections _next_book makes, widened for the parallel path."""
    # invariant 9, as in _next_embed: embedding is use of the corpus
    if collection is not None and not worker_shared._license_allows(con, collection, "embedding"):
        return []
    # a document whose encoder timed out waits for the endpoint to answer
    # someone else (app/engines/encoder_timeouts.py): passed over, and the read
    # widened by as many, so the rest still fill the call
    place = str(collection.manifest_path) if collection is not None else ""
    marked = encoder_timeouts.waiting(place) if place else 0
    want = limit + marked
    rows = []
    if scope["embed_mode"] in collections_mod.EMBEDDING_MODES:
        rows += con.execute(
            _QUEUE_ELIGIBLE,
            (config.MAX_RETRIES, config.EMBED_VERSION, want)).fetchall()
    if len(rows) < want and scope["embed_mode"] in collections_mod.BACKFILL_MODES:
        seen = {r["uid"] for r in rows}
        rows += [r for r in _backfill_rows(con, collection, want, mode=scope["embed_mode"])
                 if r["uid"] not in seen][: want - len(rows)]
    if marked:
        rows = [r for r in rows if not encoder_timeouts.passed_over(place, r["uid"])]
    return rows[:limit]


#: the embed stage cuts a candidate in the parse pool when the manifest says
#: it has at most this many chunks (`_embed_parallel`'s `prepared`)
EMBED_PREPARE_MAX_CHUNKS = 64
#: a candidate read at least this share empty (settled by `settle_empty`)
#: doubles the next read, up to EMBED_SETTLE_READ_MAX (settle-empty-ahead.md)
SETTLE_WIDEN_SHARE = 0.75
#: documents a producer keeps submitted at once when its requests are filled
#: across documents (`embeddings.Coalescer`): enough for `slots` requests of
#: the gated batch at one chunk a document (wikidata: 4 × 16), no more
EMBED_COALESCE_DOCS = 64
#: groups of embedded documents that may gather while one batch is written
#: on the writer thread (`_embed_parallel`'s `flush`); past them the stream
#: waits for the write — bounded memory, never an unbounded queue
EMBED_WRITE_BACKLOG = 4


def batch_rate(chunks: int, seconds: float) -> str:
    """The "embedded" line's tail: ' in 12.4 s, 319.8 chunks/s' — the batch's
    wall time and the rate over the chunks the encoder embedded (operator,
    2026-11-15). Minutes past 90 s; no rate where nothing was embedded."""
    seconds = max(0.0, seconds)
    took = f"{seconds:.1f} s" if seconds < 90 else f"{int(seconds // 60)} min {int(seconds % 60):02d} s"
    if chunks <= 0 or seconds <= 0:
        return f" in {took}"
    return f" in {took}, {chunks / seconds:.1f} chunks/s"


def _execute_stream(con, collection, recipe, *, slots: int | None = None,
                    keep_going=None, may_go_on=None) -> bool:
    """`_embed_parallel`, NOTED (app/node/stage_progress.py, as `_execute_step`
    is `_run_step`, noted): a step from the moment the stream has
    candidates, each batch it commits noted while it runs, so that an embed
    stage that commits nothing for the bound is said by the worker itself.
    Until 2026-12-18 only rdf and fts were noted, and with the producers on
    every document is embedded here. One dictionary write a batch committed;
    nothing of what runs when changes."""
    with stage_progress.step(getattr(collection, "name", str(collection)), "embed", None,
                             begun=False) as noted:
        noted.did = _embed_parallel(con, collection, recipe, slots=slots, keep_going=keep_going,
                                    may_go_on=may_go_on)
        return noted.did


def _embed_parallel(con, collection, recipe, *, slots: int | None = None,
                    keep_going=None, may_go_on=None) -> bool:
    """CPU-encoder collections (recipe.concurrency > 1) embed several WHOLE
    DOCUMENTS concurrently. Per-doc request concurrency cannot help a corpus
    whose documents are single chunks (PubMed abstracts); the unit of
    parallelism must be the document. Each thread derives chunks and writes
    vectors on its own manifest connection (the Lance writer lock is a real
    SQLite lock, cross-connection); manifest row updates and logging happen
    back on this thread, which owns `con`.

    WITH `slots` — the embed producers, every encoder, GPU included
    (docs/notes/scheduling.md §12). The operator's rule: at most `slots`
    documents SUBMITTED to the encoder's gate at once, and one more being
    PREPARED meanwhile (its chunks cut, its held rows read), so that the
    moment a document comes back its slot is taken by one that is ready.
    The gate admits the server's capacity at a time — one request for a GPU
    llama-server, which is what the old document-serial path guaranteed:
    the server never sees two sequences at once, the failure mode the batch
    gate guards. Without `slots` (the rollback), `recipe.concurrency`
    documents run at once, as before.

    REQUESTS FILLED ACROSS DOCUMENTS (gpu-saturation-plan.md, step 1 lever
    2): with `slots` and a gated batch above one, the documents' texts go
    through one `embeddings.Coalescer` — requests of up to the batch, `slots`
    of them at once — and up to EMBED_COALESCE_DOCS documents are submitted,
    so that requests fill when documents are short (wikidata: 1.04 chunks a
    document, ~1 text a request before). A batch of one changes nothing.

    `keep_going()` is asked before each refill: False stops taking new
    documents (a pause), and what is in flight finishes and is committed.

    ONE READ AND ONE COMMIT PER BATCH, not per document (2026-09-15).
    Measured per pubmed abstract: reading what it already held 503 ms, its
    commit 37 ms, the encoder 32 ms — ~2 documents a second with the GPU
    idle ~90 % of the time. And each one-document commit left a fragment
    that every later read scans (+0.5 ms apiece; 6,566 of them between two
    hourly compactions). So the held rows of EMBED_BATCH_DOCS candidates are
    read at once (`embeddings.held_chunks`); a worker still embeds one
    document, but leaves a one-slice document's rows in `sink`; and this
    thread commits them together (`embeddings.write_pending`), marking them
    done inside the same manifest transaction (invariant 2) — at
    EMBED_BATCH_DOCS documents, after EMBED_COMMIT_S, and when the call
    ends, SIGTERM included. A longer document still writes its own slices.
    """
    scope = db.get_scope(con)
    size = embeddings.batch_size(recipe)
    coalesce = slots is not None and size > 1
    docs = (min(slots * size, EMBED_COALESCE_DOCS) if coalesce else slots)
    window = recipe.concurrency if slots is None else docs + 1
    submitted = None if slots is None else threading.Semaphore(docs)
    group = max(window * 2, config.EMBED_BATCH_DOCS)
    rows = _embed_candidates(con, scope, group, collection)
    # whether this collection has work it could send now (the card
    # recorder's gaps, app/rage/card_record.py): yes while candidates remain, no
    # once the selection runs dry or the encoder defers
    stats.recorder().set_backlog(collection.name, bool(rows))
    if not rows:
        return worker_shared._idle(NO_CANDIDATES, repeat=False)
    # it has work: a step of the stage from here (`_execute_stream` ends it)
    stage_progress.begin(collection.name, "embed", rows[0]["uid"])
    sink = embeddings.PendingWrites()
    # WHY each document was deferred, counted by reason (München, 2026-12-02:
    # "65 document(s) deferred" every 6 s named six possible causes, not
    # which); the warning says the commonest, with its count
    deferred_why: Counter = Counter()
    deferred_why_lock = threading.Lock()

    def why_deferred(why: str, n: int = 1) -> None:
        with deferred_why_lock:
            deferred_why[" ".join(str(why).split())[:200]] += n
    co = None                       # the stream's Coalescer, made with the pool below
    # chunks embedded vs kept, for the call's log line (RULE 1's numbers)
    tally = embeddings.EmbedCounts()
    tally_lock = threading.Lock()

    # connections LENT to the documents in turn, one per document in flight,
    # opened once per call: `db.connect` runs the manifest's ALTERs and its
    # schema script, and per document that was paid ~75.9 M times on wikidata
    lent: list = []
    lent_lock = threading.Lock()

    def borrow():
        with lent_lock:
            if lent:
                return lent.pop()
        return db.connect(collection, shared=True)

    def give_back(c) -> None:
        with lent_lock:
            lent.append(c)

    def prepared(group_rows) -> dict:
        """Each SHORT candidate's chunks, cut by the parse pool's children for
        the whole group at once — the threads below cut them one by one under
        the GIL, which bound short documents: pubmed ran 31 documents/s while
        the encoder answered in 5–36 ms (STATUS.md). A long document is cut
        by its own thread as before (the encoder is its cost, and a group of
        books would sit in memory), and so is one the pool could not cut,
        whose failure stays the document's own."""
        # W2 (app/hold/chunk_text.py `take`): what her writing sister's table
        # holds whole for the same record, in one read for the group, taken
        # from there and cut by no one — short or long
        from app.hold import chunk_text
        taken = chunk_text.take(collection, group_rows)
        short = [r for r in group_rows if 0 < (r["chunks"] or 0) <= EMBED_PREPARE_MAX_CHUNKS
                 and r["uid"] not in taken]
        if not short:
            return taken
        try:
            # ASKED WITHOUT WAITING (2026-12-03, live 17:21Z): what the pool
            # cannot take at once, each thread cuts itself, as before the pool
            # cut anything. Waited for, the preparation of 128 pubmed and 130
            # wikidata documents sat ~5 min behind the pool's room
            got = parallel.chunks_for_rows(collection, short, wait_for_room=False)
        except Exception:   # noqa: BLE001 — each thread cuts its own, as before
            return taken
        return {**{r["uid"]: v for r, (ok, v) in zip(short, got) if ok}, **taken}

    # A LONG DOCUMENT THAT DECLARES ITS PEAK IS CUT UNDER THE ADMISSION
    # (2026-12-03, the fourth worker hold: the kernel killed the MAIN process
    # at 15.4 GiB). A document past EMBED_PREPARE_MAX_CHUNKS was cut by its
    # own thread here, in the worker's process, whatever its parse holds:
    # EUR-Lex declares 26 bytes per byte, and its 236-chunk act was cut here
    # 18 s before the kill. Every other parse that carries an estimate goes
    # through the pool's admission, "never into the main process unmeasured"
    # (2026-11-20, app/engines/parallel.py `compute`). So does this one now: its peak
    # at IN_PROCESS_PEAK_BYTES or more, it is cut in a child (the large lane
    # where it is large), and deferred where there is no room — never here.
    peak_k: list[float] = []

    def heavy(row) -> bool:
        if not peak_k:
            peak_k.append(parallel.peak_per_byte(collection))
        if not peak_k[0]:
            return False
        r = dict(row)
        parallel.learn_parse_sizes(collection, [r])
        return parallel.peak_of(peak_k[0], r) >= parallel.IN_PROCESS_PEAK_BYTES

    def work(row, held, cut=None):
        if worker_shared._stop.is_set():
            return (row, None, "stopped", False)
        counts = None
        # a document a backend died under is asked ALONE: outside the
        # coalescer, nothing else in flight to the encoder (R5)
        lone = encoder_timeouts.lone_needed(place, row["uid"])
        try:
            # a pool thread starts with an empty context: its requests
            # declare themselves here, or they would reach the gate at the
            # process default
            with dispatch.working_as(Level.CORPUS, collection.name), \
                    embeddings.coalescing(None if lone else co), \
                    (encoder_gate.alone() if lone else contextlib.nullcontext()):
                if cut is None and heavy(row):
                    ok, got = parallel.chunks_for_rows(collection, [row])[0]
                    if not ok:
                        if worker_shared._deferred_row(got):
                            why_deferred(f"its cut waits for room in the parse pool: {got.get('msg', '')}")
                            return (row, None, worker_deferrals.DEFERRED, False)
                        return (row, None, (f"{got.get('type')}: {got.get('msg')}" if isinstance(got, dict)
                                            else str(got))[:400], False)
                    cut = got
                chunks = cut if cut is not None else _load_chunks(row, collection)   # PREPARED
                tcon = borrow()
                try:
                    if submitted is not None:
                        # SUBMITTED: wait for one of the plugin's slots
                        while not submitted.acquire(timeout=1.0):
                            if worker_shared._stop.is_set():
                                return (row, None, "stopped", False)
                    started = time.time()
                    counts = embeddings.EmbedCounts()
                    # the validity columns of a versioned collection, as
                    # stage_embed passes them: this path did not, so the first
                    # write created Normattiva's table WITHOUT them and every
                    # later row was stripped to fit it (2026-10-13)
                    from app.engines import validity
                    nid = int(row["native_id"])
                    cols = validity.columns_for(tcon, collection, [nid]).get(nid)
                    if cols:
                        cols_of[row["uid"]] = cols      # its mark is written from them (V6)
                    try:
                        # `stop` bounds SIGTERM to one slice of a long
                        # document (stage_embed's reason: gutenberg 4656 is
                        # 5,335 chunks); the rest resumes from what is written
                        reuse = embeddings.may_reuse(row)
                        n = embeddings.upsert_book(nid, row["lang"],
                                                    chunks, collection, lock_con=tcon,
                                                    stop=_embed_stop, held=held, sink=sink,
                                                    reuse=reuse,
                                                    counts=counts, columns=cols,
                                                    **({} if reuse and _holds_all(held, nid, chunks)
                                                       else _given(tcon, collection, row, chunks)))
                        if cols and not counts.embedded and counts.reused:
                            # every vector kept, no row rewritten: the columns
                            # follow the version table in place (app/engines/validity.py)
                            embeddings.sync_columns(nid, cols, collection, lock_con=tcon, refuse=True)
                    finally:
                        if submitted is not None:
                            submitted.release()
                finally:
                    give_back(tcon)
            # Measured HERE as well as in stage_embed, because every CPU
            # encoder in the deployment takes this path and only the GPU one
            # takes the other. Recording in stage_embed alone left the Stats
            # page permanently blank for exactly the encoders it exists to
            # compare. The recorder is lock-guarded, so several document
            # threads reporting at once is fine.
            _record_embedded(collection, started, counts)
            with tally_lock:
                tally.add(counts)
            if counts.embedded:
                # the endpoint answered: evidence for a timed-out neighbour
                encoder_timeouts.answered(endpoint, place, row["uid"])
                # ...and the end of its silence, NOW: a stream that rolls over
                # runs for hours, and cleared only at its end the card said
                # "answered nothing for 102 min" over an encoder answering every
                # request (München, 2026-12-26; one dict lookup when not silent)
                encoder_silence.answered(endpoint)
                answered_here.append(True)
            else:
                encoder_timeouts.forget(place, row["uid"])
            return (row, n, None, sink.holds(int(row["native_id"])))
        except embeddings.EmbedInterrupted:
            # SIGTERM between two slices of a long document: what is written
            # stays, the document is NOT done, and resumes from it — never
            # an error, which would take it out of every selection
            why_deferred("stopped between two slices of it")
            return (row, None, worker_deferrals.DEFERRED, False)
        except Exception as e:  # noqa: BLE001 — isolated per document
            dead = worker_deferrals.endpoint_died(e)
            if dead is not None:
                # the backend died under its request: evidence, never yet an
                # error; asked alone next, blamed only for deaths of its own
                n = encoder_timeouts.died(endpoint, place, row["uid"], alone=lone)
                if n >= encoder_timeouts.KILLS_TO_BLAME:
                    return (row, None, worker_deferrals._died_blame(dead, n), False)
                unanswered.append(dead)
                why_deferred(f"the backend died under it: asked alone next "
                             f"({n} of {encoder_timeouts.KILLS_TO_BLAME} lone deaths)")
                return (row, None, worker_deferrals.DEFERRED, False)
            timeout = worker_deferrals.endpoint_timed_out(e)
            if timeout is not None:
                if counts is not None and counts.embedded:
                    # this attempt embedded part of it: not stuck, resumed later
                    encoder_timeouts.forget(place, row["uid"])
                n = encoder_timeouts.timed_out(endpoint, place, row["uid"])
                if n >= encoder_timeouts.BLAME_AFTER:
                    return (row, None, worker_deferrals._timeout_blame(timeout, n), False)
                timed_out.append(timeout)       # the hold is made on this thread's caller
                why_deferred(f"timed out: {timeout}")
                return (row, None, worker_deferrals.DEFERRED, False)
            if worker_deferrals.platform_missing(e):
                # THE DOCUMENT waits for a file the platform must carry (a pack
                # not ready, a tokenizer): no request was made, so it says
                # nothing about the encoder and must not stop the round for the
                # documents that do not need that file. wikidata, 2026-11-14/15:
                # its pack gone from the cache, half of every group deferred,
                # the refill stopped at the first, "0 texts in 0 request(s)"
                # every 10 s for 22 hours, logged as "encoder unreachable".
                platform_waits.append(e)
                return (row, None, worker_deferrals.WAITS_PLATFORM, False)
            if worker_deferrals.transient_failure(e):
                if worker_deferrals.endpoint_misconfigured(e):
                    wrong_endpoint.append(e)    # the pause is made on this thread's caller
                if worker_deferrals.resources_exhausted(e):
                    exhausted.append(e)         # said on this thread's caller, with the census
                if worker_deferrals.endpoint_unavailable(e):
                    unanswered.append(e)        # its silence kept on this thread's caller
                why_deferred(f"{type(e).__name__}: {e}")
                return (row, None, worker_deferrals.DEFERRED, False)
            return (row, None, f"{type(e).__name__}: {e}"[:400], False)

    def read_held(group_rows):
        """What these documents already hold, in ONE read. None makes each
        read its own, as before: slower, never wrong."""
        try:
            return embeddings.held_chunks(collection, [int(r["native_id"]) for r in group_rows])
        except Exception as e:  # noqa: BLE001
            worker_shared._batch_log(con, "embed", collection,
                       f"one read for {len(group_rows)} documents failed "
                       f"({type(e).__name__}: {e}); each reads its own")
            return None

    # A document only commits when ALL of its chunks are done, so a large one
    # is a long silence — a yeast chromosome is ~200 chunks and DNABERT-2 on
    # CPU answers in ~5s each, which is a quarter of an hour with nothing in
    # the log. Announcing the batch is the difference between "slow" and
    # "stuck", which an operator cannot otherwise tell apart.
    pending_chunks = sum(r["chunks"] or 0 for r in rows)
    db.log_event(con, "info", "embed",
                 f"embedding {len(rows)} document(s)"
                 + (f" / {pending_chunks} chunks" if pending_chunks else "")
                 + (f" with {recipe.concurrency} workers" if slots is None
                    else f", {slots} submitted and 1 prepared at a time"))
    # the batch's wall time, for the "embedded" line's time and chunks/s (operator, 2026-11-15)
    started = time.monotonic()

    # A SLIDING WINDOW, not a batch-and-join. Measured live on the AMD
    # instance (60 s GPU trace at 1 Hz): the batch form ran ~20 s at
    # 90-100 % and then sat ~9 s idle — every batch ended with a tail where
    # one or two workers embedded the longest book alone, then a full stop
    # while the main loop turned around. 30 % of the GPU wasted, in a
    # rhythm the operator could see. Now a worker that finishes is handed
    # the next candidate immediately, results commit on THIS thread as they
    # land, and the call keeps refilling for EMBED_STREAM_S before draining
    # — the round loop still gets control back, just less often. Nothing
    # about the requests changes: one document per worker, one text per
    # request (the batch gate's rule), document-serial inside a worker.
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
    in_flight: dict = {}          # future -> uid
    seen: set[str] = {r["uid"] for r in rows}
    first_held = read_held(rows)
    first_cut = prepared(rows)
    queue: list = [(r, first_held, first_cut.get(r["uid"])) for r in rows]
    # THE STREAM IS COUNTED FROM ITS FIRST GROUP READY (2026-12-03, live
    # 17:21Z): counted from before it, a preparation longer than the stream
    # left `refill` nothing to submit — "0 texts in 0 request(s)", no line of
    # what became of the documents, and the same batch asked again
    deadline = time.time() + getattr(config, "EMBED_STREAM_S", 120.0)
    # THE STREAM GOES ON ACROSS ITS DEADLINE (München, 2026-12-09; the operator:
    # "idle gaps between jobs", then "B"): at EMBED_STREAM_S the call stopped
    # refilling, drained its window to the last straggler, wrote its last
    # batch, closed its pool, coalescer and connections and returned; the next
    # call selected, read and cut a new group before its first request — the
    # card idle at every boundary, every 2 min. Now, with `may_go_on` (the
    # producer's own checks: embedding on, licence, vector writes, its gate,
    # the same recipe), the deadline is a ROLLOVER: the "embedded" line is
    # said for the window, its counters start again, `seen` is cut back to
    # what is still unmarked, and the stream keeps its window full. It ends
    # as before on a stop, a pause, a deferral, an empty selection, or
    # `may_go_on` false at a rollover. Without `may_go_on` the deadline ends
    # the call, as before.
    ending = False
    done_total = 0
    awaiting: dict[int, str] = {}   # book_id -> uid: embedded, its batch not yet committed
    waiting_since = 0.0
    done = deferred = 0
    wrong_endpoint: list[BaseException] = []   # 404/401/…: the collection's embedding pauses
    timed_out: list[BaseException] = []        # read timeouts: the endpoint held as busy
    exhausted: list[BaseException] = []        # out of files or space: said with the census
    answered_here: list[bool] = []             # a document the encoder answered
    unanswered: list[BaseException] = []       # the encoder away or refusing (`encoder_silence`)
    platform_waits: list[BaseException] = []   # documents waiting for a platform file (work)
    endpoint = encoder_timeouts.endpoint_of(recipe)
    place = str(collection.manifest_path)

    from app.engines import validity as validity_mod
    versioned = validity_mod.declared(collection) is not None

    #: uid -> the validity columns its vectors were written with (`work`):
    #: its mark is written only while the version table holds them (V6)
    cols_of: dict[str, dict] = {}

    def mark_done(uids, c=None) -> None:
        # the rows just written carry the version table's columns: synced
        # (app/engines/validity.py), as stage_embed marks them — each only while they
        # are still its columns (V6). `c`: the connection whose transaction
        # wrote them (the batch writer's, `write_batch`), this thread's otherwise
        from app.store import embed_marks
        embed_marks.mark_embedded(c or con, collection, uids, synced=versioned,
                                  columns={u: cols_of.pop(u) for u in uids if u in cols_of} or None)

    def record_error(uid, err, c=None) -> None:
        c = c or con
        missing = origin_missing.path_of(err)
        c.execute(
            "UPDATE documents SET retries=retries+1, error=?, updated_at=? "
            "WHERE uid=?", (f"embed: {origin_missing.message(missing) if missing else err}"[:500],
                            int(time.time()), uid))
        if missing:
            worker_deferrals._say_origin_missing(c, collection, "embed", missing)
        db.log_event(c, "error", "embed", err, uid)

    def commit(row, n, err, buffered) -> None:
        nonlocal done, deferred, waiting_since
        if err == "stopped":
            return
        if err == worker_deferrals.DEFERRED:
            # the encoder was not answering: leave the row exactly as it was
            deferred += 1
            return
        if err == worker_deferrals.WAITS_PLATFORM:
            # untouched too, and the round goes on (work's reason)
            return
        if err is not None:
            record_error(row["uid"], err)
        elif buffered:
            # embedded and not yet written: its batch's commit marks it
            if not awaiting:
                waiting_since = time.time()
            awaiting[int(row["native_id"])] = row["uid"]
        else:
            mark_done([row["uid"]])
            done += 1
            stage_progress.committed(collection.name, "embed")

    # THE BATCH IS WRITTEN OFF THE STREAM (München, 2026-12-08; the operator:
    # "Fix the gpu idle"). The commit ran on THIS thread, and while it waited
    # for the manifest's write lock (`vector_write_lock`, BEGIN IMMEDIATE,
    # held meanwhile by the corpus scan's batches and a compaction) no
    # finished document was collected and none submitted: the window drained
    # and the encoder sat idle. Measured live on wikidata, 32 py-spy samples
    # of this thread over a minute: 34 % in the flush (31 % on the lock
    # alone) with 0 documents at the encoder, 13 % with the window full; the
    # card busy 18 % over 10 min (schedule-report --gpu) while the engine
    # alone embeds 72-76 texts/s; passes of 1.5 to 34 chunks/s.
    # Now ONE writer thread, on its own manifest connection, commits a batch
    # while this thread keeps collecting and refilling; at most one batch is
    # being written and the next one gathers meanwhile. Unchanged: one Lance
    # commit and one transaction per batch, the marks inside it (invariant
    # 2), batches committed in order. Back-pressure: past
    # EMBED_WRITE_BACKLOG groups awaiting, this thread waits for the write.
    # The standard form is a single-writer queue (the "group commit" of
    # databases); a fuller one would also keep the pool and the lent
    # connections across calls, which this change does not touch.
    writer = None                   # ThreadPoolExecutor(1), made with the first batch
    writing = None                  # the future of the batch being written
    writing_uids: set = set()       # its documents, unmarked until it lands (`refill`)
    wcon: list = []                 # the writer's connection, opened on its own thread

    def writer_con():
        if not wcon:
            wcon.append(db.connect(collection, shared=True))
        return wcon[0]

    def write_batch(batch, docs) -> tuple[int, int]:
        """On the writer thread: ONE Lance commit for the batch, marked done
        inside the same manifest transaction. Returns (written, deferred)."""
        c = writer_con()
        uids = [batch[d.book_id] for d in docs]
        try:
            embeddings.write_pending(docs, collection, lock_con=c,
                                     on_written=lambda: mark_done(uids, c))
            return len(uids), 0
        except Exception as e:  # noqa: BLE001
            if worker_deferrals.transient_failure(e):
                # nothing marked: embedded again later
                why_deferred(f"the write: {type(e).__name__}: {e}", len(uids))
                return 0, len(uids)
        # not the moment's fault: one document at a time, so that only the
        # one at fault is recorded as such
        ok = dfr = 0
        for doc in docs:
            uid = batch[doc.book_id]
            try:
                embeddings.write_pending([doc], collection, lock_con=c,
                                         on_written=lambda u=uid: mark_done([u], c))
                ok += 1
            except Exception as e:  # noqa: BLE001
                if worker_deferrals.transient_failure(e):
                    dfr += 1
                    why_deferred(f"the write: {type(e).__name__}: {e}")
                else:
                    record_error(uid, f"{type(e).__name__}: {e}"[:400], c)
        return ok, dfr

    def collect_write(block: bool) -> None:
        nonlocal writing, done, deferred
        if writing is None or (not block and not writing.done()):
            return
        fut, writing = writing, None
        writing_uids.clear()
        ok, dfr = fut.result()
        done += ok
        deferred += dfr
        if ok:
            stage_progress.committed(collection.name, "embed")

    def flush(block: bool = False, final: bool = False) -> None:
        """Hand what was embedded since the last batch to the writer, unless
        a batch is being written: then it keeps gathering. `block`: wait for
        the batch being written first (back-pressure); `final`: and for this
        one too (the call's end, SIGTERM included)."""
        nonlocal writer, writing
        collect_write(block or final)
        if writing is not None or not awaiting:
            return
        batch = dict(awaiting)
        awaiting.clear()
        docs = sink.take(list(batch))
        if writer is None:
            writer = ThreadPoolExecutor(max_workers=1,
                                        thread_name_prefix=f"embed-write-{collection.name}")
        import contextvars
        writing_uids.update(batch.values())
        writing = writer.submit(contextvars.copy_context().run, write_batch, batch, docs)
        if final:
            collect_write(True)

    def settle_empty(group_rows, held) -> list:
        """The candidates the CURRENT chunker cut to nothing (`chunks` = 0,
        `tokens` = 0, written by this `FTS_VERSION`) and that hold no vector:
        marked done here, in one transaction, without a slot, a cut or an
        encoder call — what their trip through a stream ended in anyway
        (`upsert_book` writes nothing, `mark_done`). wikipedia's dump layer:
        15.76 M of the 18.8 M remaining are redirects, ~85 % of every
        stream from rowid 35 M on, 12 ms of cutting each (München,
        2026-10-30). A document that still holds vectors takes the normal
        path, whose delete removes them. Returns the rest."""
        nonlocal done
        if held is None:
            return list(group_rows)
        empty = [r for r in group_rows
                 if not (r["chunks"] or 0) and not (r["tokens"] or 0)
                 and r["fts_version"] == config.FTS_VERSION and not held.of(r["native_id"])]
        if not empty:
            return list(group_rows)
        uids = [r["uid"] for r in empty]
        own = not con.in_transaction
        try:
            if own:
                con.execute("BEGIN IMMEDIATE")
            mark_done(uids)
            if own:
                con.execute("COMMIT")
        except Exception as e:  # noqa: BLE001 — the manifest held: they take the normal path
            if own and con.in_transaction:
                con.execute("ROLLBACK")
            if not worker_deferrals.transient_failure(e):
                raise
            return list(group_rows)
        done += len(uids)
        gone = set(uids)
        return [r for r in group_rows if r["uid"] not in gone]

    # how many candidates the next read asks for: a group, wider while the
    # reads come back mostly empty (docs/notes/settle-empty-ahead.md)
    reading = group

    def refill(pool) -> None:
        nonlocal queue, reading
        while len(in_flight) < window and not worker_shared._stop.is_set() \
                and not ending and (keep_going is None or keep_going()):
            if not queue:
                # candidates committed by THIS thread are already out of the
                # selection; the ones in flight or awaiting their batch's
                # commit are not, hence `seen`
                # ...and with the batch written off the stream, the ones
                # being written are not either: the read is widened by as
                # many unmarked documents as the call holds, so it is handed
                # the next group and not the same one again (2026-12-08)
                unmarked = len(in_flight) + len(awaiting) + len(writing_uids)
                fresh = [r for r in _embed_candidates(con, scope, reading + unmarked, collection)
                         if r["uid"] not in seen][:reading]
                if not fresh:
                    stats.recorder().set_backlog(collection.name, False)
                    return
                seen.update(r["uid"] for r in fresh)
                held = read_held(fresh)
                read = len(fresh)
                fresh = settle_empty(fresh, held)
                # SLOW START over empty documents (RFC 5681 §3.1's doubling):
                # a read three quarters settled doubles the next, any other
                # is a group again
                widen = read - len(fresh) >= SETTLE_WIDEN_SHARE * read
                reading = min(max(group, config.EMBED_SETTLE_READ_MAX), reading * 2) if widen else group
                if len(fresh) > group:
                    # a wide read's real documents beyond a group go back to
                    # the selection: read again at the next refill, never held
                    seen.difference_update(r["uid"] for r in fresh[group:])
                    fresh = fresh[:group]
                if not fresh:
                    # every one was cut to nothing and is marked: the next group
                    # (wikipedia's redirects, ~85 % of a stream: the node,
                    # 2026-11-01, raised `pop from empty list` every few seconds)
                    continue
                cut = prepared(fresh)
                queue = [(r, held, cut.get(r["uid"])) for r in fresh]
            row, held, cut = queue.pop(0)
            in_flight[pool.submit(work, row, held, cut)] = row["uid"]
        stats.recorder().set_in_flight(collection.name, len(in_flight))

    def say_embedded() -> None:
        # how long the batch took and its rate (operator, 2026-11-15: "shall report in how much
        # time the chunks have been embedded and the resulting chunks/s of the batch"): the wall
        # time from the batch's announcement (or the last rollover) to now, over the chunks the
        # encoder embedded — reused ones cost no encoder time and are not counted in the rate
        db.log_event(con, "info", "embed",
                     f"embedded {done} document(s) at concurrency "
                     f"{recipe.concurrency if slots is None else slots}: "
                     f"{tally.embedded} chunks embedded, {tally.reused} reused"
                     + batch_rate(tally.embedded, time.monotonic() - started))

    def rollover() -> None:
        """At the deadline: go on (the window's line said, its counters
        started again, `seen` cut back to what is still unmarked), or end the
        stream when the producer's checks no longer hold (`may_go_on`)."""
        nonlocal deadline, ending, done, done_total, started, tally
        if ending or time.time() < deadline:
            return
        if may_go_on is None or not may_go_on():
            ending = True               # what is in flight finishes; nothing new is taken
            return
        if done:
            say_embedded()
        done_total += done
        done = 0
        with tally_lock:
            tally = embeddings.EmbedCounts()
        started = time.monotonic()
        deadline = time.time() + getattr(config, "EMBED_STREAM_S", 120.0)
        feed_record.watch(collection)      # a feed record asked or ended (measuring.md §15)
        # what is marked is out of the selection by itself; `seen` keeps only
        # what is not yet, so it never grows with the stream's length
        seen.intersection_update(set(in_flight.values()) | set(awaiting.values()) | writing_uids
                                 | {q[0]["uid"] for q in queue})

    # the first group's empty documents, as every refill's (`settle_empty`)
    left = {r["uid"] for r in settle_empty([q[0] for q in queue], first_held)}
    queue = [q for q in queue if q[0]["uid"] in left]
    pin = _pin_begin(collection, recipe)
    feed_record.watch(collection)
    try:
        if coalesce:
            co = embeddings.Coalescer(recipe, size=size, lanes=slots, name=collection.name)
        with ThreadPoolExecutor(max_workers=window) as pool:
            refill(pool)
            while in_flight:
                finished, _ = wait(list(in_flight), return_when=FIRST_COMPLETED)
                for fut in finished:
                    in_flight.pop(fut)
                    commit(*fut.result())
                if len(awaiting) >= group or (
                        awaiting and time.time() - waiting_since >= config.EMBED_COMMIT_S):
                    # the writer behind by EMBED_WRITE_BACKLOG groups: wait for it
                    flush(block=len(awaiting) >= EMBED_WRITE_BACKLOG * group)
                else:
                    collect_write(False)
                # a dead encoder must not be walked document by document:
                # stop refilling as soon as a deferral shows up; and when a
                # whole group's worth has waited for the platform with nothing
                # embedded, the rest of the corpus is not walked this round
                rollover()
                if deferred == 0 and not (len(platform_waits) >= group and not (done or done_total)
                                          and not awaiting):
                    refill(pool)
                stats.recorder().set_in_flight(collection.name, len(in_flight))
        flush(final=True)   # what was embedded is written, SIGTERM included
    finally:
        if writer is not None:
            # a batch being written ends its transaction before the call returns
            writer.shutdown(wait=True)
        for c in wcon:
            c.close()
        if co is not None:
            co.close()
            db.log_event(con, "info", "embed",
                         f"requests filled across documents: {co.texts} texts in "
                         f"{co.requests} request(s) of up to {size}")
        stats.recorder().set_in_flight(collection.name, 0)
        if deferred or worker_shared._stop.is_set() or (keep_going is not None and not keep_going()):
            stats.recorder().set_backlog(collection.name, False)   # held back, not waiting
        _pin_end(pin)
        with lent_lock:
            for c in lent:
                c.close()
            lent.clear()
    if exhausted:
        worker_deferrals.say_exhausted(con, "embed", exhausted[-1])
    if wrong_endpoint:
        worker_deferrals._pause_embedding(con, collection, wrong_endpoint[-1])
    elif done or done_total:
        worker_deferrals._endpoint_answered(con, collection)
    if timed_out and not answered_here:
        # timed out and answered nobody: a hung backend is sent nothing more
        # for a while (an answer to anyone else releases it)
        worker_deferrals._hold_busy(con, collection, endpoint, timed_out[-1])
    if (timed_out or unanswered) and not answered_here:
        # answered nobody: its silence, said on the card past the alarm
        worker_deferrals._endpoint_silent(con, collection, endpoint, (unanswered or timed_out)[-1])
    if done:
        say_embedded()
    if platform_waits:
        # the serial path's one line, not "encoder unreachable" every round
        worker_deferrals._say_platform_missing(con, collection, "embed", platform_waits[-1])
    if deferred:
        said = "; ".join(f"{n} × {why}" for why, n in deferred_why.most_common(3))
        more = len(deferred_why) - 3
        db.log_event(con, "warn", "embed",
                     f"{deferred} document(s) deferred: "
                     + (said + (f"; {more} other reason(s)" if more > 0 else "") if said
                        else "no reason recorded")
                     + "; untouched, and retried when it answers again")
    # Nothing embedded and something deferred means the endpoint is down:
    # report no work so the caller yields the round rather than spinning
    # through the rest of the corpus against a dead encoder.
    if not (done or done_total):
        worker_shared._idle(f"{len(rows)} candidate(s) selected, none embedded"
              + (": each deferred (the line above says why)" if deferred else ""))
    return bool(done or done_total)


#: EMBEDDING STOPS WITH THE MODE TOO, at the same unit SIGTERM already has: a
#: slice (invariant 2; EMBED_SLICE_CHUNKS). Seen live the evening this landed
#: (2026-09-19): in "download/seeding only" the producers took no new document,
#: and the two in flight went on — the model pool served 470 embedding requests in the
#: next 100 s, and a large book is thousands of chunks (5.3 h for the largest).
#: "Pause: nothing is running" cannot wait hours. `upsert_book` raises
#: EmbedInterrupted between slices; what is written stays, the document is
#: deferred untouched, and it resumes from there when everything runs again.
_embed_stop = worker_shared._AnyStop(worker_shared._stop, worker_shared._parse_held)

#: collection -> (the reason last said, when, monotonic)
_idle_said: dict[str, tuple[str, float]] = {}
IDLE_SAY_EVERY_S = 600.0
NO_CANDIDATES = ("no document waits for embedding (each in scope is embedded, "
                 "errored, or not yet through rdf and fts)")


def _say_idle(con, collection) -> None:
    """The producer's one line on why it has no stream: on change, and again
    every IDLE_SAY_EVERY_S while the reason holds (unless it is the resting
    "nothing to embed")."""
    why, repeat = getattr(worker_shared._idle_local, "why", None) or (
        "no stream, and no reason given (a defect: name it)", True)
    now = time.monotonic()
    last = _idle_said.get(collection.name)
    if last is not None and last[0] == why and (
            not repeat or now - last[1] < IDLE_SAY_EVERY_S):
        return
    _idle_said[collection.name] = (why, now)
    db.log_event(con, "info", "embed", f"embedding idle: {why}"[:500])
