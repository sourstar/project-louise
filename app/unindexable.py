"""A document indexed earlier that its origin now declares NOT INDEXABLE
leaves every index at once.

gutenberg's parser 10 (2026-10-22) made pg673 — the 1913 Webster in raw
GCIDE markup, whose catalogue entry says "This book's encoding is broken" —
an `UnindexableDocument`. Writing that error takes the document out of every
selection, but the lexical index still held its 13,003 chunks and the
catalog its title, and the Ask page searches both: an error alone left the
markup in the results. `withdraw` removes the document's lexical entries,
its vectors and its catalog row; the worker calls it where a stage meets the
corpus fact, BEFORE the error is written, so a stop in between leaves a
document that raises again and is withdrawn again (idempotent), never one
marked withdrawn that still answers.

WHAT THE MANIFEST SAYS OF THE VECTORS GOES WITH THEM (2026-12-18). After the
delete (app/embed_marks.py, "NOT DONE": after, never before), each document is
not embedded and holds no earlier version, and the provenance of its rows is
removed. The worker and `louise dev unindexable` wrote the two marks
themselves; discovery's retraction and `hold.identity` cleared `embed_done`
alone (`db.degrade`, the tombstone), so a retired document kept the version of
rows it no longer held — and read as holding an older version's vectors when
its origin listed it again. None removed `chunk_verification`: an archive or a
bundle stayed credited with vectors that were gone (the ledger's recount,
bundles/genesis.py, counts those rows), nor `chunk_hashes`, 06 §6.3's "the
hash of every chunk text this peer holds a vector for".
"""
from __future__ import annotations

from typing import Any

#: uids per write transaction of `_vectors_gone` (embed_marks.UNHELD_UIDS)
_WINDOW = 500


def _vectors_gone(con, collection, uids: list[str]) -> None:
    """After the rows of `uids` were deleted whole and the delete is durable:
    their marks (`embed_marks.mark_dropped`: the table is asked, a declined
    document kept), then the rows' provenance and text hashes, a window a
    transaction. `con` in autocommit, no transaction open. Repeatable."""
    from app import embed_marks
    embed_marks.mark_dropped(con, collection, uids, window=_WINDOW)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN "
                                        "('chunk_verification', 'chunk_hashes')")}
    for i in range(0, len(uids), _WINDOW):
        part = uids[i:i + _WINDOW]
        books = sorted(embed_marks._books_of(part))
        con.execute("BEGIN IMMEDIATE")
        try:
            if "chunk_verification" in tables:
                con.execute(f"DELETE FROM chunk_verification WHERE uid IN ({','.join('?' * len(part))})", part)
            if books and "chunk_hashes" in tables:
                con.execute(f"DELETE FROM chunk_hashes WHERE native_id IN ({','.join('?' * len(books))})",
                            books)
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise


def withdraw(con, collection, uid: str) -> dict[str, Any]:
    """`uid`'s lexical entries, vectors and catalog row gone. A failure to
    write an index raises (the caller defers: nothing is recorded on the
    document)."""
    from app import catalog, embeddings, fts
    row = con.execute("SELECT rowid, native_id, lang FROM documents WHERE uid=?", (uid,)).fetchone()
    if row is None:
        return {"uid": uid, "withdrawn": False}
    try:
        book = int(row["native_id"])
    except (TypeError, ValueError):
        book = None
    if book is not None:
        fts.delete_book(row["lang"] or "und", book, collection)
        embeddings.delete_book(book, collection, lock_con=con)
        _vectors_gone(con, collection, [uid])
    catalog.delete_rows(collection, [row["rowid"]])
    return {"uid": uid, "withdrawn": True, "book_id": book}


def withdraw_many(con, collection, uids, *, vectors: bool = True) -> int:
    """`withdraw` for many documents, one commit per index rather than one
    per document (the commit is what costs: fts.delete_books) — what the
    origin RETRACTED in one discovery batch (06 §6.1's deletion signal,
    app/discovery.py): a day of PubMed's update files can delete hundreds.
    Same rule as `withdraw`: a failure to write an index raises, and the
    caller defers. Returns how many documents were found. `vectors=False`:
    the lexical entries and catalogue rows alone — what the worker derives
    from its own parse, for a document whose vectors stay (app/hold/carry.py,
    the A1c re-derive, 2026-11-19)."""
    from app import catalog, embeddings, fts
    uids = sorted(set(uids))
    rows = []
    for i in range(0, len(uids), 900):
        part = uids[i:i + 900]
        rows += con.execute("SELECT rowid, uid, native_id, lang FROM documents WHERE uid IN "
                            f"({','.join('?' * len(part))})", part).fetchall()
    by_group: dict[str, list[int]] = {}
    books: list[int] = []
    held: list[str] = []
    for row in rows:
        try:
            book = int(row["native_id"])
        except (TypeError, ValueError):
            continue
        books.append(book)
        held.append(row["uid"])
        lang = row["lang"] or "und"
        if lang == fts.MULTILINGUAL:
            fts.delete_book(lang, book, collection)      # its sections may sit in several groups
        else:
            by_group.setdefault(fts.group_for(lang), []).append(book)
    for group, ids in sorted(by_group.items()):
        fts.delete_books(group, ids, collection)
    if books and vectors:
        embeddings.delete_books(books, collection, lock_con=con)
        _vectors_gone(con, collection, held)
    if rows:
        catalog.delete_rows(collection, [r["rowid"] for r in rows])
    return len(rows)
