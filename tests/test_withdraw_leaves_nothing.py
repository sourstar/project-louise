"""WHAT THE MANIFEST SAYS OF A DOCUMENT'S VECTORS GOES WITH THEM (2026-12-18).

A document that leaves the indexes (app/engines/unindexable.py: not indexable,
retracted by its origin, retired for another id) has its vector rows deleted.
The manifest says three more things about those rows, and two of the paths
left them: `embed_version` (0 = no earlier version's rows are held) and the
rows' provenance, `chunk_verification` — who made a vector that was imported,
which the ledger's recount reads.
"""
import shutil
from pathlib import Path

import numpy as np
import pytest

from app.engines import collections as collections_mod, discovery, embeddings, unindexable
from app.store import config, db
from app.bundles import ledger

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


def test_a_retired_document_holds_no_version_and_no_provenance(held):
    """Discovery's retraction and `hold.identity`: `withdraw_many`, then the
    tombstone or `db.degrade`, which clear `embed_done` and nothing else of
    these. The version stayed: listed again by its origin (`db.revive`), the
    document read as holding an older version's vectors, with none held."""
    c, con, a, b, rows = held
    assert unindexable.withdraw_many(con, c, [a, b]) == 2
    con.execute("BEGIN IMMEDIATE")
    db.degrade(con, a, b)
    con.execute("COMMIT")
    for uid in (a, b):
        assert _in_table(c, rows[uid]) == set() and _marks(con, uid) == (0, 0)
        assert _provenance(con, uid) == set() and _hashes(con, uid) == 0
    assert unindexable.withdraw_many(con, c, [a, b]) == 2, "again, as discovery does after its commit"
    assert _marks(con, a) == (0, 0)


def test_the_lexical_side_alone_leaves_the_vectors_and_their_marks(held):
    c, con, a, _b, rows = held
    assert unindexable.withdraw_many(con, c, [a], vectors=False) == 1
    assert len(_in_table(c, rows[a])) == 3 and _marks(con, a) == (1, E) and len(_provenance(con, a)) == 3


def test_one_document_withdrawn_is_the_same(held):
    c, con, a, b, rows = held
    assert unindexable.withdraw(con, c, a)["withdrawn"] is True
    assert _in_table(c, rows[a]) == set() and _marks(con, a) == (0, 0)
    assert _provenance(con, a) == set() and _hashes(con, a) == 0
    assert len(_in_table(c, rows[b])) == 2 and _marks(con, b) == (1, E) and _hashes(con, b) == 2, \
        "no other document touched"


def test_a_declined_document_keeps_its_mark(held):
    c, con, a, _b, rows = held
    con.execute("UPDATE documents SET embed_done=-1, embed_version=? WHERE uid=?", (E, a))
    unindexable.withdraw(con, c, a)
    assert _in_table(c, rows[a]) == set() and _marks(con, a) == (-1, E) and _provenance(con, a) == set()
