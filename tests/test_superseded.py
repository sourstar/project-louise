"""app/ask/superseded.py: a hit on a degraded document answers as the document
in its place (operator, 2026-12-13: "The articles remain searchable until
then; the updated version is returned")."""
from __future__ import annotations

import pytest

from app.engines import collections as collections_mod
from app.store import db
from app.ask import retrieval, superseded

OLD, NEW, ORPHAN, LOST = "wikipedia:10000000010", "wikipedia:1000010000000010", "wikipedia:11", "wikipedia:12"


@pytest.fixture
def con(tmp_path, isolated_config):
    c = collections_mod.Collection(
        name="wikipedia", plugin="wikipedia", profile=None, embed_mode_default=None,
        corpus_dir=tmp_path, manifest_path=tmp_path / "manifest.db",
        fts_dir=tmp_path / "fts", lance_dir=tmp_path / "lancedb")
    con = db.connect(c)
    for uid, scope in ((OLD, 1), (NEW, 1), (ORPHAN, 1)):
        nid = uid.split(":")[1]
        con.execute("INSERT INTO documents(uid, source, native_id, path, title, in_scope) VALUES(?,?,?,?,?,?)",
                    (uid, "wikipedia", nid, "x", "Moon", scope))
    con.execute("BEGIN IMMEDIATE")
    db.degrade(con, OLD, NEW, superseded.SERVED_WHY)
    db.degrade(con, ORPHAN, LOST, superseded.SERVED_WHY)     # its successor is not held
    con.execute("COMMIT")
    yield con
    con.close()


def _hit(uid: str, seq: int, source: str, version: int = 1) -> dict:
    return {"chunk_id": f"{uid}:{seq}:{version}", "book_id": int(uid.split(":")[1]), "source": source,
            "text": f"{uid} {seq}"}


def test_an_archive_vector_hit_and_its_twins_text_hit_are_one_record_the_twins(con):
    vector = [_hit(OLD, 3, "dense"), _hit(ORPHAN, 0, "dense")]
    text = [_hit(NEW, 0, "fts:en", version=7)]
    assert superseded.remap(con, [text, vector]) == 1
    old = vector[0]
    assert (old["record"], old["superseded"], old["book_id"]) == (NEW, OLD, 1000010000000010)
    assert old["chunk_id"] == f"{OLD}:3:1", "the chunk that matched keeps its own id (its provenance)"
    assert retrieval.record_of(vector[1]) == ORPHAN, "a successor not held maps nothing"
    merged = retrieval._merge_rrf([text, vector])
    assert [retrieval.record_of(m) for m in merged][:1] == [NEW]
    assert NEW in {retrieval.record_of(m) for m in merged} and OLD not in {retrieval.record_of(m) for m in merged}
    one = next(m for m in merged if retrieval.record_of(m) == NEW)
    assert set(one["leg_ranks"]) == {"text", "vector"}, "both legs voted for the one record"


def test_a_document_in_scope_and_a_hit_already_mapped_are_left_alone(con):
    hits = [_hit(NEW, 0, "dense"), {**_hit(OLD, 0, "dense"), "record": "wikipedia:99"}]
    assert superseded.remap(con, [hits]) == 0
    assert [retrieval.record_of(h) for h in hits] == [NEW, "wikipedia:99"]


def test_a_manifest_that_cannot_answer_maps_nothing(con):
    con.execute("DROP TABLE degraded")
    hits = [_hit(OLD, 0, "dense")]
    assert superseded.remap(con, [hits]) == 0 and "record" not in hits[0]
