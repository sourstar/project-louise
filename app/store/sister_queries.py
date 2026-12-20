"""THE SISTERS' STATEMENTS ON `documents` (02 §2.7; app/hold/parse_share.py,
text_index.py, maintain_share.py, chunk_text.py; worker_rdf.copy_round): each
named here, with its row in app/manifest_queries.toml (who runs it, what its
cost follows). Read on a sister's manifest, or written on her own."""
from __future__ import annotations

#: the columns that say which record version a row is (text_index.same_record)
RECORD = "uid, content_hash, txt_hash, path, mtime, size"
_P_COLS = ("rowid AS rid, uid, native_id, content_hash, txt_hash, path, mtime, size, lang, "
           "fts_done, fts_version")

#: one of her rows by uid, only while its parse is pending
PARSE_ROW = (f"SELECT {_P_COLS} FROM documents WHERE uid=? AND in_scope=1 AND rdf_done=0 "
             f"AND error IS NULL")
#: a walk window of her pending parse on the integer key (the `+`s keep the scope index out)
PARSE_WALK = (f"SELECT {_P_COLS} FROM documents WHERE rowid>? AND rowid<=? AND +in_scope=1 "
              f"AND +rdf_done=0 AND error IS NULL ORDER BY rowid LIMIT ?")
#: what a sister's parse wrote, by uid
PARSE_SOURCE = (f"SELECT {RECORD}, rdf_done, error, title, authors, lang, subjects, bookshelves, work "
                f"FROM documents WHERE uid=?")
#: one of her own-parse rows (no sister holds its version), still pending
OWN_ROW = ("SELECT * FROM documents WHERE uid=? AND in_scope=1 AND rdf_done=0 AND error IS NULL "
           "AND retries<?")
#: the highest rowid: where a walk ends
TOP = "SELECT MAX(rowid) FROM documents"
#: a sister's parse copied onto her row, guarded on the row read being the same
#: record version, its parse still pending, no error since; `{fts}` resets her index marks
COPY_PARSE = (
    "UPDATE documents SET title=?,authors=?,lang=?,subjects=?,bookshelves=?,work=?,"
    "work_kind=?,work_kind_basis=?,work_kind_v=?,rdf_done=1,updated_at=?{fts} "
    "WHERE rowid=? AND +uid=? AND content_hash IS ? AND txt_hash IS ? AND path IS ? "
    "AND mtime IS ? AND size IS ? AND rdf_done=0 AND error IS NULL")
#: a sister's row by uid, with its parse state (the amendments' copy)
RECORD_ROW = f"SELECT {RECORD}, rdf_done, error FROM documents WHERE uid=?"
#: her rows by uid, a list of at most 500
RECORDS_BY_UIDS = "SELECT " + RECORD + " FROM documents WHERE uid IN ({marks})"
#: her parse re-opened, a list of at most 500
RESET_RDF_BY_UIDS = "UPDATE documents SET rdf_done=0 WHERE uid IN ({marks})"
#: a writer's embedded documents and their content hashes, a list of at most 500
EMBEDDED_HASHES = ("SELECT uid, content_hash FROM documents WHERE uid IN ({marks}) "
                   "AND embed_done=1 AND error IS NULL AND content_hash IS NOT NULL")
#: whole rows by uid, a list of at most 500
ROWS_BY_UIDS = "SELECT * FROM documents WHERE uid IN ({marks})"
