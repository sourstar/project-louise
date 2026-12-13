"""tools/wikipedia_supersede.py: in a re-creation at parser 7, the archive-layer
documents whose page the dump run holds go — text index, catalogue, vectors,
then manifest rows — and the archive articles the run no longer holds stay."""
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


def test_a_dry_run_counts_and_writes_nothing(held):
    c, con = held
    before = _uids(con)
    out = tool.run(con, c, SOURCE, log=lambda *_: None)
    assert (out["superseded"], out["removed"], out["kept"]) == (2, 2, 1)
    assert (out["text_entries"], out["catalogue_entries"], out["with_vectors"]) == (2, 2, 2)
    assert _uids(con) == before


def test_the_superseded_go_with_every_trace_and_the_rest_stay(held):
    c, con = held
    out = tool.run(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (out["removed"], out["interrupted"]) == (2, False)
    keep = {_uid(KEPT), _uid(DUMP)}
    assert _uids(con) == keep
    assert fts.books_held("en", GONE, c) == 0 and fts.books_held("en", [KEPT, DUMP], c) == 2
    assert set(embeddings.books_with_vectors(ARCHIVE + [DUMP], c)) == {KEPT, DUMP}
    assert {r[0] for r in con.execute("SELECT uid FROM embed_queue")} == keep
    assert {int(r[0]) for r in con.execute("SELECT native_id FROM chunk_hashes")} == {KEPT, DUMP}
    again = tool.run(con, c, SOURCE, apply=True, log=lambda *_: None)
    assert (again["superseded"], again["removed"], again["kept"]) == (0, 0, 1)


def test_then_a_scan_at_parser_7_lists_the_pages_the_dump_now_reads(held):
    c, con = held
    tool.run(con, c, SOURCE, apply=True, log=lambda *_: None)
    discovery.sync_collection(con, c)
    assert {native_id_of(EN, 10), native_id_of(EN, 11)} <= {int(r[0]) for r in con.execute(
        "SELECT native_id FROM documents")}
    assert _uid(GONE[0]) not in _uids(con), "the scan at 7 does not bring the archive's row back"


def test_a_stop_ends_it_at_a_batch_boundary(held):
    c, con = held
    stop = threading.Event()
    stop.set()
    out = tool.run(con, c, SOURCE, apply=True, batch=1, stop=stop, log=lambda *_: None)
    assert (out["removed"], out["interrupted"]) == (1, True)
    assert tool.run(con, c, SOURCE, apply=True, log=lambda *_: None)["removed"] == 1


def test_a_collection_at_parser_6_is_refused(held):
    c, con = held
    with pytest.raises(SystemExit, match="parser 6"):
        tool.run(con, c, SOURCE.at_parser_version(6), log=lambda *_: None)
    assert len(_uids(con)) == 4


def test_the_window_query_is_a_rowid_range(held):
    _, con = held
    plan = " ".join(r[-1] for r in con.execute("EXPLAIN QUERY PLAN " + tool._LAYER1, (0, 10, 10 ** 12)))
    assert "INTEGER PRIMARY KEY" in plan and "TEMP B-TREE" not in plan, plan
