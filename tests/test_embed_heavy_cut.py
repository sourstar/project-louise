"""A LONG DOCUMENT THAT DECLARES ITS PEAK IS CUT UNDER THE ADMISSION (2026-12-03,
the fourth worker hold: the kernel killed the worker's MAIN process at 15.4
GiB). The embed stage cut every document past EMBED_PREPARE_MAX_CHUNKS in its
own thread, in the worker's process, whatever its parse holds — EUR-Lex's
236-chunk act 18 s before the kill. Now one whose declared peak reaches
IN_PROCESS_PEAK_BYTES is cut by the pool (`parallel.chunks_for_rows`), and
deferred, never cut here, when the pool has no room for it."""
from app.engines import embeddings, parallel
from app.node import worker_embed
from tests.test_embed_producers import RECIPE, _collection, _feed_once


def _heavy_one(tmp_path, monkeypatch, answer):
    c, con = _collection(tmp_path)
    rows = _feed_once(monkeypatch, con)
    heavy_uid = rows[0]["uid"]
    con.execute("UPDATE documents SET size = 50000000 WHERE uid = ?", (heavy_uid,))   # 50 MB x 26 = 1.2 GiB
    con.execute("UPDATE documents SET size = 1000 WHERE uid <> ?", (heavy_uid,))
    con.commit()
    rows[:] = con.execute("SELECT rowid AS rid, * FROM documents").fetchall()
    monkeypatch.setattr(parallel, "peak_per_byte", lambda collection: 26.0)
    monkeypatch.setattr(parallel, "learn_parse_sizes", lambda collection, rows: 0)
    here: list[str] = []
    pooled: list[list[str]] = []
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: here.append(row["uid"]) or [{"text": "x"}])

    def chunks_for_rows(collection, rows_, **_kw):
        pooled.append([r["uid"] for r in rows_])
        return [answer] * len(rows_)
    monkeypatch.setattr(parallel, "chunks_for_rows", chunks_for_rows)
    monkeypatch.setattr(embeddings, "upsert_book", lambda *a, **k: 1)
    worker_embed._embed_parallel(con, c, RECIPE, slots=2)
    return con, heavy_uid, here, pooled


def test_a_heavy_long_document_is_cut_by_the_pool_never_here(tmp_path, monkeypatch):
    con, heavy, here, pooled = _heavy_one(tmp_path, monkeypatch, (True, [{"text": "x"}]))
    assert pooled == [[heavy]], "the heavy one alone, through the pool's admission"
    assert heavy not in here and len(here) == 2, "the light ones are cut here, as before"
    assert con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0] == 3


def test_a_heavy_document_the_pool_has_no_room_for_is_deferred_not_cut_here(tmp_path, monkeypatch):
    con, heavy, here, pooled = _heavy_one(tmp_path, monkeypatch,
                                          (False, {"type": "MemoryWait", "msg": "no room for 1.2 GiB"}))
    assert pooled == [[heavy]] and heavy not in here
    row = con.execute("SELECT embed_done, error FROM documents WHERE uid = ?", (heavy,)).fetchone()
    assert tuple(row) == (0, None), "deferred: not done, and no error"
    assert con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0] == 2


def test_a_plugin_that_declares_no_peak_cuts_its_long_documents_here_as_before(tmp_path, monkeypatch):
    c, con = _collection(tmp_path)
    _feed_once(monkeypatch, con)
    con.execute("UPDATE documents SET size = 50000000")
    con.commit()
    here: list[str] = []
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: here.append(row["uid"]) or [{"text": "x"}])
    monkeypatch.setattr(parallel, "chunks_for_rows", lambda *a: (_ for _ in ()).throw(AssertionError("pooled")))
    monkeypatch.setattr(embeddings, "upsert_book", lambda *a, **k: 1)
    worker_embed._embed_parallel(con, c, RECIPE, slots=2)
    assert len(here) == 3
