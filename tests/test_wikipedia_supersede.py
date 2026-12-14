"""tools/wikipedia_supersede.py: in a re-creation at parser 7, the archive-layer
documents whose page the dump run holds are DEGRADED for their dump twin,
their vectors and index entries kept (operator, 2026-12-13: "Keep the old
embeddings as long as the updated articles are not re-embedded with cdc
chunker"); `--retire` removes one only once its twin is embedded; the
archive articles the run no longer holds stay in layer 1."""
from __future__ import annotations

import threading

import numpy as np
import pytest

from app import catalog, collections as collections_mod, db, discovery, embeddings, fts
from app.plugins.wikipedia import SOURCE
from app.plugins.wikipedia.ids import native_id_of
from tests.test_wikipedia_parser7 import corpus  # noqa: F401 — the fixture: archive 10, 11, 12; run 10, 11, 20
from tools import wikipedia_supersede as tool

EN = "en"
ARCHIVE = [native_id_of(EN, p, archive=True) for p in (10, 11, 12)]
GONE = ARCHIVE[:2]                  # the run holds 10 and 11
KEPT = ARCHIVE[2]                   # the run no longer holds 12
DUMP = native_id_of(EN, 20)


def _uid(nid: int) -> str:
    return f"wikipedia:{nid}"


@pytest.fixture
def held(corpus, tmp_path, isolated_config):  # noqa: F811
    c = collections_mod.Collection(
        name="wikipedia.next", plugin="wikipedia", profile=None, embed_mode_default=None,
        corpus_dir=corpus, manifest_path=tmp_path / "n" / "manifest.db",
        fts_dir=tmp_path / "n" / "fts", lance_dir=tmp_path / "n" / "lancedb")
    con = db.connect(c)
    for nid in ARCHIVE + [DUMP]:
        con.execute("INSERT INTO documents(uid, source, native_id, path, lang, title, rdf_done, "
                    "fts_done, embed_done) VALUES(?,?,?,?,?,?,1,1,1)",
                    (_uid(nid), "wikipedia", str(nid), "x", EN, f"page {nid}"))
    docs = con.execute("SELECT rowid, uid, native_id, lang, title FROM documents").fetchall()
    fts.index_books([(r["lang"], int(r["native_id"]),
                      [{"id": f"{r['uid']}:0:1", "chapter": "", "text": f"the moon {r['native_id']}"}])
                     for r in docs], c)
    catalog.write(c, [(r["rowid"], r["title"], "", "", r["lang"]) for r in docs])
    embeddings._create_table(embeddings._conn(c), [
        {"id": f"{_uid(b)}:0:1", "book_id": b, "lang": EN, "seq": 0, "chapter": "",
         "text": "Moon\npara one", "vector": np.ones(4, dtype=np.float32)} for b in ARCHIVE + [DUMP]])
    for r in docs:
        con.execute("INSERT INTO embed_queue(uid, priority, ts) VALUES(?,0,0)", (r["uid"],))
        con.execute("INSERT INTO chunk_hashes(text_hash, chunk_id, native_id) VALUES(?,?,?)",
                    (r["uid"].encode(), f"{r['uid']}:0:1", int(r["native_id"])))
    yield c, con
    con.close()
    fts.close_all()
    catalog.close_all()


def _uids(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT uid FROM documents")}


def _scope(con, nid: int) -> int:
    return con.execute("SELECT in_scope FROM documents WHERE uid=?", (_uid(nid),)).fetchone()[0]


def _add_twins(con, embedded: dict[int, int]) -> None:
    """The dump twins of pages 10 and 11, as a scan at 7 lists them, with
    their embed marks."""
    for page, done in embedded.items():
        nid = native_id_of(EN, page)
        con.execute("INSERT INTO documents(uid, source, native_id, path, lang, title, embed_done) "
                    "VALUES(?,?,?,?,?,?,?)", (_uid(nid), "wikipedia", str(nid), "x", EN, f"page {page}", done))


def test_a_dry_run_counts_and_writes_nothing(held):
    c, con = held
    out = tool.degrade(con, c, SOURCE, log=lambda *_: None)
    assert (out["superseded"], out["kept"]) == (2, 1)
    assert {_scope(con, n) for n in ARCHIVE} == {1}


def test_degrading_keeps_every_vector_and_index_entry(held):
    c, con = held
    out = tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (out["superseded"], out["interrupted"]) == (2, False)
    assert [_scope(con, n) for n in GONE] == [db.SCOPE_DEGRADED] * 2 and _scope(con, KEPT) == 1
    by = dict(con.execute("SELECT uid, by FROM degraded").fetchall())
    assert by == {_uid(GONE[0]): _uid(native_id_of(EN, 10)), _uid(GONE[1]): _uid(native_id_of(EN, 11))}
    assert set(embeddings.books_with_vectors(ARCHIVE + [DUMP], c)) == set(ARCHIVE + [DUMP])
    assert fts.books_held("en", ARCHIVE, c) == 3
    again = tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (again["superseded"], again["kept"]) == (0, 1), "a degraded row is out of the selection"


def test_a_scan_at_parser_7_lists_the_twins_and_leaves_the_degraded_as_they_are(held):
    c, con = held
    tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    discovery.sync_collection(con, c)
    assert {native_id_of(EN, 10), native_id_of(EN, 11)} <= {int(r[0]) for r in con.execute(
        "SELECT native_id FROM documents")}
    assert [_scope(con, n) for n in GONE] == [db.SCOPE_DEGRADED] * 2


def test_retire_removes_only_those_whose_twin_is_embedded(held):
    c, con = held
    tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    _add_twins(con, {10: 1, 11: 0})
    dry = tool.retire(con, c, SOURCE, log=lambda *_: None)
    assert (dry["removed"], dry["waiting"], dry["with_vectors"]) == (1, 1, 1)
    assert _uid(GONE[0]) in _uids(con)
    out = tool.retire(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (out["removed"], out["waiting"], out["interrupted"]) == (1, 1, False)
    assert _uid(GONE[0]) not in _uids(con) and _uid(GONE[1]) in _uids(con)
    assert set(embeddings.books_with_vectors(ARCHIVE + [DUMP], c)) == {GONE[1], KEPT, DUMP}
    assert fts.books_held("en", [GONE[0]], c) == 0 and fts.books_held("en", [GONE[1], KEPT], c) == 2
    assert _uid(GONE[0]) not in {r[0] for r in con.execute("SELECT uid FROM embed_queue")}
    assert _uid(GONE[0]) not in {r[0] for r in con.execute("SELECT uid FROM degraded")}
    assert GONE[0] not in {int(r[0]) for r in con.execute("SELECT native_id FROM chunk_hashes")}


def test_a_declined_twin_keeps_its_archive_document_answering(held):
    c, con = held
    tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    _add_twins(con, {10: -1, 11: -1})
    out = tool.retire(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (out["removed"], out["waiting"]) == (0, 2)


def test_a_stop_ends_retire_at_a_batch_boundary(held):
    c, con = held
    tool.degrade(con, c, SOURCE, apply=True, log=lambda *_: None)
    _add_twins(con, {10: 1, 11: 1})
    stop = threading.Event()
    stop.set()
    out = tool.retire(con, c, SOURCE, apply=True, batch=1, stop=stop, log=lambda *_: None)
    assert (out["removed"], out["interrupted"]) == (1, True)
    assert tool.retire(con, c, SOURCE, apply=True, log=lambda *_: None)["removed"] == 1


def test_a_collection_at_parser_6_is_refused(held):
    c, con = held
    for action in (tool.degrade, tool.retire):
        with pytest.raises(SystemExit, match="parser 6"):
            action(con, c, SOURCE.at_parser_version(6), log=lambda *_: None)
    assert {_scope(con, n) for n in ARCHIVE} == {1}


def test_the_window_queries_are_rowid_ranges(held):
    _, con = held
    for sql, args in ((tool._LAYER1, (0, 10, 10 ** 12)),
                      (tool._SERVING, (0, 10, 10 ** 12, db.SCOPE_DEGRADED, "x"))):
        plan = " ".join(r[-1] for r in con.execute("EXPLAIN QUERY PLAN " + sql, args))
        assert "INTEGER PRIMARY KEY" in plan and "TEMP B-TREE" not in plan, plan
