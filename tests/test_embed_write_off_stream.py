"""A batch's write never stops the stream (München, 2026-12-08; the operator:
"Fix the gpu idle").

The parallel embed path committed each batch on its own thread; while that
commit waited for the manifest's write lock (the corpus scan's batches hold
it), no finished document was collected and none submitted, and the encoder
sat idle: on wikidata 34 % of the stream in the flush, the card busy 18 %.
The batch is now written by one writer thread, on its own connection, while
the stream keeps going — bounded by EMBED_WRITE_BACKLOG groups.
"""
import threading
import time

from app.engines import collections as collections_mod, embeddings
from app.store import db
from app.node import worker
from app.node import worker_embed


def _seed(con, n):
    for i in range(n):
        con.execute("INSERT INTO documents(uid,source,native_id,path,lang,in_scope,"
                    "rdf_done,fts_done,embed_done,chunks) VALUES(?,?,?,?,?,1,1,1,0,1)",
                    (f"gutenberg:{i}", "gutenberg", str(i), f"/x/{i}", "en"))
    con.commit()


def _setup(isolated_config, monkeypatch, n):
    c = collections_mod.default_collection()
    con = db.connect(c)
    _seed(con, n)
    scope = db.get_scope(con); scope["embed_mode"] = "all"; db.set_scope(con, scope)
    recipe = collections_mod.EmbedRecipe(url="u", api="openai", model="m", dtype="f16",
                                         ctx=512, concurrency=3)
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, col: [{"text": "t", "tokens": 1}])
    monkeypatch.setattr(worker.config, "EMBED_BATCH_DOCS", 5)     # a group of 6 (window 3 × 2)
    monkeypatch.setattr(worker.config, "EMBED_COMMIT_S", 0.05)
    monkeypatch.setattr(worker.config, "EMBED_STREAM_S", 30.0)
    monkeypatch.setattr(worker_embed, "EMBED_WRITE_BACKLOG", 4)          # 24 documents may gather
    return c, con, recipe


def test_the_stream_goes_on_while_a_batch_waits_for_the_lock(isolated_config, monkeypatch):
    c, con, recipe = _setup(isolated_config, monkeypatch, 120)
    lock = threading.Lock()
    state = {"upserts": 0, "writing": 0, "max_writing": 0, "during_first": None,
             "writer_threads": set(), "marked_in_write": 0}

    def fake_upsert(native_id, lang, chunks, collection, lock_con=None, sink=None, **kw):
        time.sleep(0.005)
        sink.put(embeddings.PendingDoc(int(native_id), [{"id": f"x:{native_id}"}], False, 0))
        with lock:
            state["upserts"] += 1
        return 1
    monkeypatch.setattr(worker.embeddings, "upsert_book", fake_upsert)

    first = {"done": False}

    def fake_write(docs, collection=None, lock_con=None, on_written=None):
        with lock:
            state["writing"] += 1
            state["max_writing"] = max(state["max_writing"], state["writing"])
            state["writer_threads"].add(threading.current_thread().name)
        assert lock_con is not None and lock_con is not con, "the writer's own connection"
        if not first["done"]:
            # the first batch waits 0.8 s for the lock, as behind the scan
            at = state["upserts"]
            time.sleep(0.8)
            state["during_first"] = state["upserts"] - at
            first["done"] = True
        lock_con.execute("BEGIN IMMEDIATE")
        on_written()
        lock_con.execute("COMMIT")
        with lock:
            state["marked_in_write"] += len(docs)
            state["writing"] -= 1
    monkeypatch.setattr(worker.embeddings, "write_pending", fake_write)

    assert worker_embed._embed_parallel(con, c, recipe) is True
    done = con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0]
    assert done == 120 == state["marked_in_write"], "every document written and marked, by its batch"
    assert state["max_writing"] == 1, "one batch written at a time"
    assert all(n.startswith("embed-write-") for n in state["writer_threads"]), state["writer_threads"]
    # the stream kept going while the first batch waited: ~0.8 s of documents
    # at 5 ms × 3 threads would be hundreds; bounded at 4 groups of 6 awaiting
    # plus the window in flight
    assert state["during_first"] >= 12, f"the stream stopped for the write ({state['during_first']})"
    assert state["during_first"] <= 4 * 6 + 3 + 6, f"no back-pressure ({state['during_first']})"


def test_a_write_deferred_by_a_busy_manifest_marks_nothing(isolated_config, monkeypatch):
    """A transient failure of the write (the lock not had) defers its batch:
    nothing marked, no error on a document — retried next time."""
    import sqlite3
    c, con, recipe = _setup(isolated_config, monkeypatch, 12)

    def fake_upsert(native_id, lang, chunks, collection, lock_con=None, sink=None, **kw):
        sink.put(embeddings.PendingDoc(int(native_id), [{"id": f"x:{native_id}"}], False, 0))
        return 1
    monkeypatch.setattr(worker.embeddings, "upsert_book", fake_upsert)

    def busy(docs, collection=None, lock_con=None, on_written=None):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(worker.embeddings, "write_pending", busy)

    worker_embed._embed_parallel(con, c, recipe)
    rows = con.execute("SELECT embed_done, error, retries FROM documents").fetchall()
    assert all(r["embed_done"] == 0 and r["error"] is None and r["retries"] == 0 for r in rows)
