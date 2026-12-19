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

ITS VECTORS GO THROUGH THE ONE DOOR (app/engines/vector_removal.py, 2026-12-18): the
rows, and with them what the manifest says of them — not embedded, no
earlier version held, no provenance. Each caller wrote those marks its own
way before (the worker, `louise dev unindexable`), and two wrote none of the
version's (discovery's retraction and `hold.identity`, through
`db.degrade`): a retired document kept the version of rows it no longer
held. `con` therefore has NO write transaction open here.
"""
from __future__ import annotations

from typing import Any


def withdraw(con, collection, uid: str) -> dict[str, Any]:
    """`uid`'s lexical entries, vectors and catalog row gone. A failure to
    write an index raises (the caller defers: nothing is recorded on the
    document)."""
    from app.store import catalog, fts
    from app.engines import vector_removal
    row = con.execute("SELECT rowid, native_id, lang FROM documents WHERE uid=?", (uid,)).fetchone()
    if row is None:
        return {"uid": uid, "withdrawn": False}
    try:
        book = int(row["native_id"])
    except (TypeError, ValueError):
        book = None
    if book is not None:
        fts.delete_book(row["lang"] or "und", book, collection)
        vector_removal.remove(con, collection, uids=[uid])
    catalog.delete_rows(collection, [row["rowid"]])
    return {"uid": uid, "withdrawn": True, "book_id": book}


def withdraw_many(con, collection, uids, *, vectors: bool = True) -> int:
    """`withdraw` for many documents, one commit per index rather than one
    per document (the commit is what costs: fts.delete_books) — what the
    origin RETRACTED in one discovery batch (06 §6.1's deletion signal,
    app/engines/discovery.py): a day of PubMed's update files can delete hundreds.
    Same rule as `withdraw`: a failure to write an index raises, and the
    caller defers. Returns how many documents were found. `vectors=False`:
    the lexical entries and catalogue rows alone — what the worker derives
    from its own parse, for a document whose vectors stay (app/hold/carry.py,
    the A1c re-derive, 2026-11-19)."""
    from app.store import catalog, fts
    from app.engines import vector_removal
    uids = sorted(set(uids))
    rows = []
    for i in range(0, len(uids), 900):
        part = uids[i:i + 900]
        rows += con.execute("SELECT rowid, uid, native_id, lang FROM documents WHERE uid IN "
                            f"({','.join('?' * len(part))})", part).fetchall()
    by_group: dict[str, list[int]] = {}
    books: list[str] = []
    for row in rows:
        try:
            book = int(row["native_id"])
        except (TypeError, ValueError):
            continue
        books.append(row["uid"])
        lang = row["lang"] or "und"
        if lang == fts.MULTILINGUAL:
            fts.delete_book(lang, book, collection)      # its sections may sit in several groups
        else:
            by_group.setdefault(fts.group_for(lang), []).append(book)
    for group, ids in sorted(by_group.items()):
        fts.delete_books(group, ids, collection)
    if books and vectors:
        vector_removal.remove(con, collection, uids=books)
    if rows:
        catalog.delete_rows(collection, [r["rowid"] for r in rows])
    return len(rows)
