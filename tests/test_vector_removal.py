"""A DOCUMENT'S VECTORS ARE REMOVED IN ONE PLACE (app/engines/vector_removal.py;
docs/notes/architecture-layout.md §5.8, stage 3).

Two kinds of test. What the door DOES: the rows, and with them everything the
manifest says of them, in the order that never lets a mark say more than the
table holds. And WHO MAY DELETE: the tree is read, as the Lance, licence and
cache tests read it — Lance's own delete is called from `embeddings` and the
named writers, `embeddings`' deleters from the door and the named sites, and
each list only goes down.
"""
import re
import shutil
from pathlib import Path

import numpy as np
import pytest

from app.engines import collections as collections_mod, discovery, embeddings, vector_removal
from app.store import config, db
from app.bundles import ledger

APP = Path(__file__).resolve().parent.parent / "app"
FIXTURE_CORPUS = Path(__file__).parent / "fixtures" / "gutenberg-mini" / "corpus"
E = config.EMBED_VERSION
DIM = 8


def _rows(uid: str, n: int) -> list[dict]:
    book = int(uid.rsplit(":", 1)[1])
    rng = np.random.default_rng(book)
    return [{"id": f"{uid}:{k}:1", "book_id": book, "lang": "en", "seq": k, "chapter": "",
             "text": f"{uid} says {k}", "vector": rng.standard_normal(DIM).astype(np.float32)}
            for k in range(n)]


@pytest.fixture
def held(tmp_path, isolated_config):
    """A collection of the mini corpus, two of its documents embedded: `a`
    with three rows an ARCHIVE made, `b` with two made here."""
    corpus = tmp_path / "corpus_g"
    shutil.copytree(FIXTURE_CORPUS, corpus)
    c = collections_mod.Collection(
        name="g", plugin="gutenberg", profile=None, embed_mode_default=None,
        corpus_dir=corpus, manifest_path=tmp_path / "g" / "manifest.db",
        fts_dir=tmp_path / "g" / "fts", lance_dir=tmp_path / "g" / "lancedb")
    con = db.connect(c)
    discovery.sync_collection(con, c)
    a, b = [r[0] for r in con.execute("SELECT uid FROM documents WHERE error IS NULL ORDER BY uid LIMIT 2")]
    rows = {a: _rows(a, 3), b: _rows(b, 2)}
    embeddings.upsert_chunks(rows[a] + rows[b], collection=c, dtype="f32")
    con.execute("BEGIN IMMEDIATE")
    con.execute("UPDATE documents SET embed_done=1, embed_version=? WHERE uid IN (?,?)", (E, a, b))
    ledger.mark_imported(con, [r["id"] for r in rows[a]], a, "genesis:archive", "sha256:" + "a" * 64)
    for uid in (a, b):
        embeddings.record_chunk_hashes(con, int(uid.rsplit(":", 1)[1]), rows[uid])
    con.execute("COMMIT")
    yield c, con, a, b, rows
    con.close()


def _marks(con, uid):
    return tuple(con.execute("SELECT embed_done, embed_version FROM documents WHERE uid=?", (uid,)).fetchone())


def _in_table(c, rows) -> set[str]:
    return set(embeddings.vectors_by_chunk_id([r["id"] for r in rows], collection=c))


def _provenance(con, uid) -> set[str]:
    return {r[0] for r in con.execute("SELECT chunk_id FROM chunk_verification WHERE uid=?", (uid,))}


def _hashes(con, uid) -> int:
    return con.execute("SELECT COUNT(*) FROM chunk_hashes WHERE native_id=?",
                       (int(uid.rsplit(":", 1)[1]),)).fetchone()[0]


# ---- what the door does ------------------------------------------------------

def test_a_document_removed_whole_is_not_embedded_and_nothing_of_it_is_left(held):
    c, con, a, b, rows = held
    assert _in_table(c, rows[a]) and _provenance(con, a) and _hashes(con, a) == 3
    got = vector_removal.remove(con, c, uids=[a])
    assert got == {"documents": 1, "reset": 1, "unheld": 1, "rows": 0}
    assert _in_table(c, rows[a]) == set(), "its rows"
    assert _marks(con, a) == (0, 0), "not embedded, no earlier version held"
    assert _provenance(con, a) == set(), "who made them: an archive credited with rows that are gone"
    assert _hashes(con, a) == 0, "06 §6.3: the hashes of the texts this peer holds a vector for"
    assert len(_in_table(c, rows[b])) == 2 and _marks(con, b) == (1, E) and _hashes(con, b) == 2, \
        "no other document touched"
    assert vector_removal.remove(con, c, uids=[a]) == {"documents": 1, "reset": 0, "unheld": 0, "rows": 0}, \
        "a second call changes nothing"


def test_rows_removed_leave_the_version_while_a_row_is_left(held):
    c, con, a, _b, rows = held
    first, rest = rows[a][0]["id"], [r["id"] for r in rows[a][1:]]
    got = vector_removal.remove(con, c, chunk_ids=[first])
    assert got == {"documents": 1, "reset": 1, "unheld": 0, "rows": 1}
    assert _in_table(c, rows[a]) == set(rest)
    assert _marks(con, a) == (0, E), "not done; its version kept: the rows left are held and searched"
    assert _provenance(con, a) == set(rest), "the provenance of the rows that went, and of no other"
    got = vector_removal.remove(con, c, chunk_ids=rest)
    assert got["unheld"] == 1 and _marks(con, a) == (0, 0) and _provenance(con, a) == set()


def test_a_document_whose_rows_span_two_windows_is_judged_by_the_last(held):
    c, con, a, _b, rows = held
    got = vector_removal.remove(con, c, chunk_ids=[r["id"] for r in rows[a]], window=2)
    assert got == {"documents": 1, "reset": 1, "unheld": 1, "rows": 3}
    assert _in_table(c, rows[a]) == set() and _marks(con, a) == (0, 0)


def test_a_declined_document_is_left_as_it_is(held):
    c, con, a, _b, rows = held
    con.execute("UPDATE documents SET embed_done=-1, embed_version=? WHERE uid=?", (E, a))
    got = vector_removal.remove(con, c, uids=[a])
    assert _in_table(c, rows[a]) == set() and _marks(con, a) == (-1, E)
    assert got["reset"] == 0


def test_the_mark_is_committed_before_the_rows_go(held, monkeypatch):
    """THE ORDER. Seen from ANOTHER connection while the delete runs: the
    document is already not embedded and its provenance gone. A delete that
    fails leaves exactly that — a document waiting to be embedded whose rows
    are still there — never one marked embedded with nothing behind it."""
    c, con, a, _b, rows = held
    seen = {}

    def refused(books, collection, lock_con=None):
        other = db.connect(c)
        try:
            seen["marks"] = _marks(other, a)
            seen["provenance"] = _provenance(other, a)
        finally:
            other.close()
        raise RuntimeError("retryable commit conflict")
    monkeypatch.setattr(embeddings, "delete_books", refused)
    with pytest.raises(RuntimeError, match="commit conflict"):
        vector_removal.remove(con, c, uids=[a])
    assert seen == {"marks": (0, E), "provenance": set()}
    assert len(_in_table(c, rows[a])) == 3 and _marks(con, a) == (0, E)
    assert not con.in_transaction, "nothing left open on the caller's connection"
    monkeypatch.undo()
    assert vector_removal.remove(con, c, uids=[a])["unheld"] == 1, "the caller's next call finishes it"
    assert _marks(con, a) == (0, 0)


def test_a_document_embedded_between_the_mark_and_the_rows_is_not_left_done(held):
    """BESIDE A RUNNING WORKER: the embed stage may take a document the
    moment step 1 commits, write its rows and mark it done — and the delete
    then takes the rows it wrote. The door's last step clears that mark."""
    c, con, a, _b, rows = held

    def worker_then_delete(ids):
        other = db.connect(c)
        try:
            other.execute("UPDATE documents SET embed_done=1, embed_version=? WHERE uid=?", (E, a))
        finally:
            other.close()
        return embeddings.delete_chunks(ids, collection=c)
    got = vector_removal.remove(con, c, chunk_ids=[r["id"] for r in rows[a]], delete=worker_then_delete)
    assert _marks(con, a) == (0, 0) and got["unheld"] == 1


def test_inside_a_write_transaction_it_refuses_and_touches_nothing(held):
    c, con, a, _b, rows = held
    con.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(vector_removal.InsideATransaction, match="nothing was touched"):
            vector_removal.remove(con, c, uids=[a])
    finally:
        con.execute("ROLLBACK")
    assert len(_in_table(c, rows[a])) == 3 and _marks(con, a) == (1, E) and len(_provenance(con, a)) == 3


def test_nothing_named_is_no_work(held):
    c, con, *_ = held
    assert vector_removal.remove(con, c) == {"documents": 0, "reset": 0, "unheld": 0, "rows": 0}


# ---- the callers that go through it -----------------------------------------

def test_a_retired_document_holds_no_version_and_no_provenance(held):
    """What discovery's retraction and `hold.identity` call (`withdraw_many`,
    then `db.degrade`, which resets `embed_done` and nothing else of these):
    before the door a retired document kept the version of rows it no longer
    held and the archive's credit for them."""
    from app.engines import unindexable
    c, con, a, b, rows = held
    assert unindexable.withdraw_many(con, c, [a, b]) == 2
    for uid in (a, b):
        assert _in_table(c, rows[uid]) == set() and _marks(con, uid) == (0, 0)
        assert _provenance(con, uid) == set() and _hashes(con, uid) == 0


def test_the_lexical_side_alone_leaves_the_vectors_and_their_marks(held):
    from app.engines import unindexable
    c, con, a, _b, rows = held
    assert unindexable.withdraw_many(con, c, [a], vectors=False) == 1
    assert len(_in_table(c, rows[a])) == 3 and _marks(con, a) == (1, E) and len(_provenance(con, a)) == 3


def test_one_document_withdrawn_is_the_same(held):
    from app.engines import unindexable
    c, con, a, _b, rows = held
    assert unindexable.withdraw(con, c, a)["withdrawn"] is True
    assert _in_table(c, rows[a]) == set() and _marks(con, a) == (0, 0) and _provenance(con, a) == set()


# ---- who may delete -----------------------------------------------------------

def _sources():
    for p in sorted(APP.rglob("*.py")):
        yield p.relative_to(APP).as_posix(), p.read_text(encoding="utf-8")


#: Lance's own delete on a vector table (`<table>.delete(<filter>)`: every
#: call of a method named `delete` in app/ that is not a web route), by
#: module. `embeddings` is the table's writer. The others are named, each with
#: what its delete is:
LANCE_DELETES = {
    "engines/embeddings.py": 7,   # the writer: its upserts' delete-then-insert, and the deleters
    "bundles/importer.py": 1,     # REPLACE: a bundle's document, deleted then written (invariant 2)
    "bundles/genesis.py": 1,      # REPLACE: an archive's batch, deleted then written
    "store/figure_vectors.py": 1,  # the figures' own table (app/store/figure_vectors.py), not the chunks'
    "hold/carry.py": 2,           # DEBT: `drop-producer`'s own two filters, its three steps written out
}
_LANCE_DELETE = re.compile(r"^(?!\s*@).*\.delete\(", re.M)

#: `embeddings.delete_book`, `delete_books`, `delete_chunks` called from
#: outside `embeddings`, by module:
DELETER_CALLS = {
    "engines/vector_removal.py": 2,  # THE DOOR
    "hold/truncate.py": 1,        # REPLACE: a window stopped before its cursor goes again from nothing
    "hold/rechunk.py": 1,         # REPLACE: the same
    "share/accept.py": 1,         # the deleter handed to the door by share's withdraw (`delete=`)
    "hold/carry.py": 5,           # DEBT: reconcile, recut, drop-producer, drop-rows: the steps written out
    "hold/refit.py": 1,           # DEBT: its reset step (marks, rows, version), stage 4's to move
}
_DELETER = re.compile(r"\bembeddings\.(?:delete_book|delete_books|delete_chunks)\(")


def _counted(pattern) -> dict[str, int]:
    return {rel: n for rel, text in _sources() if (n := len(pattern.findall(text)))}


def test_lance_s_delete_is_called_by_the_table_s_writer_and_the_named_few():
    found = _counted(_LANCE_DELETE)
    assert set(found) <= set(LANCE_DELETES), \
        f"a new module deletes rows of a vector table itself: {sorted(set(found) - set(LANCE_DELETES))} — " \
        f"a removal goes through app/engines/vector_removal.py, a writer's own replace through app/engines/embeddings.py"
    more = {m: (n, LANCE_DELETES[m]) for m, n in found.items() if n > LANCE_DELETES[m]}
    assert not more, f"more deletes than listed (found, listed): {more}"
    assert found == LANCE_DELETES, \
        f"the list is out of date — a delete that is gone is struck off: {found}"


def test_the_deleters_are_called_by_the_door_and_the_named_few():
    found = _counted(_DELETER)
    found.pop("engines/embeddings.py", None)
    assert set(found) <= set(DELETER_CALLS), \
        f"a new caller deletes a document's vectors without the door: " \
        f"{sorted(set(found) - set(DELETER_CALLS))} — call vector_removal.remove (the rows, the marks and " \
        f"the provenance change together)"
    more = {m: (n, DELETER_CALLS[m]) for m, n in found.items() if n > DELETER_CALLS[m]}
    assert not more, f"more calls than listed (found, listed): {more}"
    assert found == DELETER_CALLS, f"the list is out of date — a call that is gone is struck off: {found}"


def test_the_debt_only_goes_down():
    assert LANCE_DELETES["hold/carry.py"] <= 2
    assert DELETER_CALLS["hold/carry.py"] + DELETER_CALLS["hold/refit.py"] <= 6
