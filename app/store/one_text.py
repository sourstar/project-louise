"""ONE TEXT FOR MANY RECORDS (operator, 2026-12-26: "Decision 2 A", "now build
the one text per newspaper title embedding"; docs/notes/
internetculturale-collection.md §6): what a document's own manifest row says
of the TITLE it is an issue of.

A periodical's issues are records of their own, and their descriptions are one
text, the periodical's. Every issue is held; ONE of each title's carries the
text: it alone is in the text index, the catalogue index and the encoder's
candidates. The others are HELD BACK: their records are whole, they are listed
by date under the title's one hit, and nothing about them is in a published
file (this is the node's own state, as every stage mark is).

THE ROW is `documents.work`, "what work this document is an edition of", in
the form of a title:

    {"title":"CFI0351259","date":"1868-03-12","issue":"12"}            held back
    {"title":"CFI0351259","date":"1868-03-05","issue":"11","text":1}   carries the text

Its keys stand in this order, so one index on the column gives a title's
issues by date with no sort (`INDEX`). Two values of one plugin only
(app/engines/embed_select.py `ONE_TEXT`); gutenberg's `{"author":…` never
starts like it.

RECORDS OF ONE DESCRIPTION are the same case (2026-12-26): a photographer's
forty shots of one sitting, each a record, all described in the same words.
Their "title" is `alike(text)`, a digest of the text itself, so what one
carries is exactly what the others would have.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Iterable

HEAD = '{"title":'
#: every title's rows, on the column's own order: `HEAD <= work < END`
END = '{"title";'
CARRIES = ',"text":1}'
#: built by the pass, on a manifest that has titles (app/engines/one_text_pass.py)
INDEX = "CREATE INDEX IF NOT EXISTS idx_documents_work ON documents(work)"
#: a row held back, as a condition; never NULL, so it may be negated
HELD_BACK = (f"(substr(COALESCE(work,''),1,{len(HEAD)})='{HEAD}' "
             f"AND substr(work,-{len(CARRIES)})<>'{CARRIES}')")


#: a title that is no title: the records whose text is the same
ALIKE = "="


def alike(text: str) -> str:
    """The name of the group of records described by exactly `text`."""
    return ALIKE + hashlib.blake2b(text.encode("utf-8"), digest_size=12).hexdigest()


def value(title: str, date: str | None, issue: str | None, *, text: bool = False) -> str:
    """The row's word of a document that is an issue of `title`."""
    said: dict[str, Any] = {"title": str(title), "date": str(date or ""), "issue": str(issue or "")}
    if text:
        said["text"] = 1
    return json.dumps(said, ensure_ascii=False, separators=(",", ":"))


def read(work: str | None) -> dict[str, Any] | None:
    """`{title, date, issue[, text]}`, or None where the row names no title."""
    if not work or not work.startswith(HEAD):
        return None
    try:
        return json.loads(work)
    except ValueError:
        return None


def carries(work: str | None) -> bool:
    return bool(work) and work.startswith(HEAD) and work.endswith(CARRIES)


def held_back(work: str | None) -> bool:
    return bool(work) and work.startswith(HEAD) and not work.endswith(CARRIES)


def with_text(work: str, text: bool) -> str:
    """The same row's word, carrying the title's text or not."""
    said = read(work) or {}
    return value(said.get("title", ""), said.get("date"), said.get("issue"), text=text)


def span(title: str, since: str = "") -> tuple[str, str]:
    """`(from, before)`: the column's range that is `title`'s issues, from the
    date `since`."""
    head = HEAD + json.dumps(str(title), ensure_ascii=False)
    return head + (f',"date":{json.dumps(since)[:-1]}' if since else ","), head + "-"


#: a title's issues in date order, from the range's start
ISSUES_SQL = ("SELECT uid, native_id, work FROM documents WHERE work >= ? AND work < ? AND +in_scope=1 "
              "AND +error IS NULL ORDER BY work LIMIT ?")
#: how many there are, with the first and the last date stated
COUNT_SQL = ("SELECT COUNT(*) n, MIN(work) first, MAX(work) last FROM documents WHERE work >= ? AND work < ? "
             "AND +in_scope=1 AND +error IS NULL")
#: the row that carries a title's text
CARRIER_SQL = (f"SELECT uid, native_id, lang FROM documents WHERE work >= ? AND work < ? "
               f"AND substr(work,-{len(CARRIES)})='{CARRIES}' AND +in_scope=1 AND +error IS NULL LIMIT 1")
#: rows' words by uid, a list of at most 500
WORKS_BY_UIDS = "SELECT uid, work FROM documents WHERE uid IN ({marks})"
#: the same by native id
WORKS_BY_NATIVE = "SELECT native_id, work FROM documents WHERE source=? AND native_id IN ({marks})"

# the pass's (app/engines/one_text_pass.py)
#: is anything left to parse? The scope index's prefix, LIMIT 1
PENDING_SQL = "SELECT 1 FROM documents WHERE in_scope=1 AND rdf_done=0 AND error IS NULL AND retries<? LIMIT 1"
#: the titles' rows in the index's order, from a (work, rowid) cursor
WALK_SQL = ("SELECT rowid AS rid, native_id, work, embed_done, bookshelves, "
            "(in_scope=1 AND error IS NULL) AS held, rdf_done FROM documents "
            f"WHERE (work, rowid) > (?, ?) AND work < '{END}' ORDER BY work, rowid LIMIT ?")
#: a row's word moved, unless the parse has rewritten it since it was read
MOVE_SQL = ("UPDATE documents SET work=?, embed_done=CASE WHEN embed_done=? THEN ? ELSE embed_done END{fts} "
            "WHERE rowid=? AND +work=?")
#: the catalogue entries of the rows given a text, a list of at most 500
CATALOG_SQL = "SELECT rowid, title, authors, subjects, lang FROM documents WHERE rowid IN ({marks})"
#: a window of the parsed documents, for the slices embedded
SLICE_WALK_SQL = ("SELECT rowid AS rid, work, embed_done, bookshelves FROM documents "
                  "WHERE rowid>? AND rowid<=? AND +rdf_done=1 ORDER BY rowid")
SLICE_SQL = "UPDATE documents SET embed_done=? WHERE rowid=? AND +embed_done=?"

_YEAR = re.compile(r"\d{4}")


def year_of(date: str | None) -> str:
    """The year a stored date starts with, "" where none is stated."""
    m = _YEAR.match(date or "")
    return m[0] if m else ""


def works_of(con, uids: Iterable[str]) -> dict[str, str | None]:
    uids, out = list(uids), {}
    for i in range(0, len(uids), 500):
        part = uids[i:i + 500]
        out.update(tuple(r) for r in con.execute(WORKS_BY_UIDS.format(marks=",".join("?" * len(part))), part))
    return out


def moved_since(con, read_as: dict[str, str | None]) -> set[str]:
    """Of these rows (uid -> its word as it was read), the ones held back then
    and not now, or the other way: what was written for them is for a choice
    that has moved. Asked inside the write transaction that marks them."""
    asked = {u: w for u, w in read_as.items() if w and w.startswith(HEAD)}
    now = works_of(con, asked) if asked else {}
    return {u for u, w in asked.items() if held_back(now.get(u)) != held_back(w)}
