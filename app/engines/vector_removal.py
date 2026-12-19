"""A DOCUMENT'S VECTORS REMOVED — the one way in (docs/notes/architecture-layout.md
§5.8, stage 3; 2026-12-18).

WHY ONE PLACE. Four paths deleted rows of the vector table and left the
document marked embedded (2026-11-07: share's withdraw of a faulty bundle,
`hold collection forget --kinds vectors`, `hold vectors check --drop`, the
worker's not-indexable withdraw). Each was repaired where it stood, and each
repair wrote the marks its own way: the worker in a CASE of its own,
`louise dev unindexable` unconditionally (a declined document's -1 with
them), share after the delete, carry and refit before it and again after.
Only carry's also removed the rows' provenance. The rule was right five
times and written five times; the sixth path would have had to remember it.

WHAT CHANGES WITH THE ROWS. The manifest says three things about a
document's vectors, and a delete that leaves any of them is the defect:

  - `documents.embed_done`    1 = every chunk has a vector here. The embed
                              stage never selects such a document again.
  - `documents.embed_version` 0 = no row of an earlier version is held
                              (app/store/embed_marks.py, "NOT HELD").
  - `chunk_verification`      who made a vector that was imported: a bundle
                              and its producer, an archive (the archive's
                              credit is counted from it, bundles/genesis.py).
                              Absence means "made here" (bundles/ledger.py).
  - `chunk_hashes`            "the hash of every chunk text this peer holds a
                              vector for" (06 §6.3), where every row of the
                              document goes.

THE ORDER, and why it is this one. THE MARK NEVER SAYS MORE THAN THE TABLE
HOLDS — the same rule as invariant 2's "a stage marks done only AFTER its
durable commit", read for a removal: the mark goes BEFORE the rows.

  1. `embed_done = 0`, and the provenance of the rows gone, committed
     (BEGIN IMMEDIATE). A stop here leaves a document marked not embedded
     whose rows still exist: it is embedded again, the rows reused or
     replaced — never lost.
  2. the rows, under the vector write lock (`embeddings.delete_books`,
     `delete_chunks`: the manifest's RESERVED lock, bundles/writer_lock.py).
  3. after the delete is durable, the table is asked which of the documents
     still hold a row (`embed_marks.mark_dropped`, strict): none left is
     version 0; some left keeps its version (the rows are still held and
     searched). `embed_done = 0` is written again with it, which is what
     makes step 1 safe BESIDE A RUNNING WORKER: a document the embed stage
     took between 1 and 2 had the rows it wrote deleted in 2 — its second
     `embed_done = 1` is cleared here. One it embeds after 3 is embedded.

Every step can be repeated, and a second call changes nothing: a caller
stopped anywhere runs the door again. What the worker does next is the
collection's embed setting (embed_marks.py, "NOT DONE").

NOT HERE. A REPLACE — a writer's own delete-then-insert of the rows it is
about to write (invariant 2: `embeddings.upsert_chunks`, the bundle and
archive importers, a window of `rechunk` or `truncate` that goes again) — is
not a removal: its writer marks the document after its insert. The store
removed WHOLE (`hold collection forget --kinds vectors`: the folder set
aside, then `embed_marks.unmark_manifest`) is one function already. The
queues of work (`embed_queue`, `verify_queue`) are drained by their readers.
The lexical index and the catalogue have their own marks (app/engines/unindexable.py
calls this for the vectors and those for the rest).

WHO MAY DELETE ROWS is held by tests/test_vector_removal.py: `embeddings`
alone calls Lance's delete on the table, and its `delete_book(s)` and
`delete_chunks` are called from here and from the named REPLACE sites; the
callers that still write the steps themselves (carry, refit) are listed
there as a debt that only goes down.

The standard this stands in for is a transaction over both stores. Lance and
SQLite share none (two-phase commit would need a coordinator's log and a
recovery pass over both: more machinery than the three repeatable steps, and
Lance's own transactions are per table version, not across a database);
adopting one would pay only if a third store joined the write.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

from app.store import embed_marks

#: documents, or chunk ids, per three-step window: one short write
#: transaction, one hold of the vector write lock, one ask of the table
#: (hold.carry's WINDOW, and embed_marks.UNHELD_UIDS)
WINDOW = 500

_NOT_DONE = "UPDATE documents SET embed_done=0 WHERE uid IN ({marks}) AND embed_done=1"


class InsideATransaction(RuntimeError):
    """The door was called with a write transaction open on its connection:
    its first step could not commit before the rows go, and a rollback would
    leave a document marked embedded with nothing behind it."""


def _tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                                      "('chunk_verification', 'chunk_hashes')")}


def _marks(con, uids: list[str]) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    for i in range(0, len(uids), WINDOW):
        part = uids[i:i + WINDOW]
        for uid, done, version in con.execute(
                f"SELECT uid, embed_done, embed_version FROM documents WHERE uid IN "
                f"({','.join('?' * len(part))})", part):
            out[uid] = (int(done or 0), int(version or 0))
    return out


def _first(con, uids: list[str], tables: set[str], *, whole: bool, chunk_ids: list[str]) -> None:
    """Step 1, one transaction: not done, the rows' provenance gone."""
    marks = ",".join("?" * len(uids))
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute(_NOT_DONE.format(marks=marks), uids)
        if "chunk_verification" in tables:
            if whole:
                con.execute(f"DELETE FROM chunk_verification WHERE uid IN ({marks})", uids)
            else:
                con.execute(f"DELETE FROM chunk_verification WHERE chunk_id IN "
                            f"({','.join('?' * len(chunk_ids))})", chunk_ids)
        if whole and "chunk_hashes" in tables:
            books = sorted(embed_marks._books_of(uids))
            if books:
                con.execute(f"DELETE FROM chunk_hashes WHERE native_id IN "
                            f"({','.join('?' * len(books))})", books)
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def remove(con, collection, *, uids: Iterable[str] = (), chunk_ids: Iterable[str] = (),
           delete: Callable[[list[str]], Any] | None = None, window: int = WINDOW,
           log: Callable[[str], None] | None = None) -> dict[str, int]:
    """The vectors of `uids` (every row of each document) and the rows
    `chunk_ids` gone from `collection`'s table, and the manifest behind `con`
    saying so — in the three steps above, a `window` at a time.

    `con`: the collection's manifest, in autocommit and with NO transaction
    open (`InsideATransaction` otherwise: nothing is touched). `delete`: how
    the rows `chunk_ids` go, for a caller that was handed its deleter (share's
    withdraw: the acceptor resolves the gated local collection only when a
    row goes); it is given the ids of one window. A failure to delete RAISES
    with step 1 committed: the documents wait to be embedded and their rows
    are still there — the caller defers and calls again.

    Returns `{"documents": named, "reset": of which the marks changed,
    "unheld": of which no row is left, "rows": the chunk ids given}`."""
    if con.in_transaction:
        raise InsideATransaction(
            "vector_removal.remove needs its first step committed before the rows go; "
            "the caller's write transaction is open: nothing was touched")
    from app.engines import embeddings
    whole = sorted({str(u) for u in uids})
    ids = sorted({str(c) for c in chunk_ids})
    out = {"documents": 0, "reset": 0, "unheld": 0, "rows": len(ids)}
    if not whole and not ids:
        return out
    step = max(1, int(window))
    tables = _tables(con)
    named = sorted(set(whole) | {embeddings._uid_of_chunk(c) for c in ids})
    before = _marks(con, named)
    out["documents"] = len(named)
    say = (lambda m: log(m)) if log else None
    for i in range(0, len(whole), step):
        part = whole[i:i + step]
        _first(con, part, tables, whole=True, chunk_ids=[])
        books = sorted(embed_marks._books_of(part))
        if books:
            embeddings.delete_books(books, collection, lock_con=con)
        out["unheld"] += embed_marks.mark_dropped(con, collection, part, window=step, log=say)["unheld"]
    for i in range(0, len(ids), step):
        part = ids[i:i + step]
        of = sorted({embeddings._uid_of_chunk(c) for c in part})
        _first(con, of, tables, whole=False, chunk_ids=part)
        if delete is not None:
            delete(part)
        else:
            embeddings.delete_chunks(part, collection=collection, lock_con=con)
        out["unheld"] += embed_marks.mark_dropped(con, collection, of, window=step, log=say)["unheld"]
    after = _marks(con, named)
    out["reset"] = sum(1 for u in named if before.get(u) != after.get(u))
    return out
