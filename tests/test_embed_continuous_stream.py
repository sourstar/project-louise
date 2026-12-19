"""THE STREAM GOES ON ACROSS ITS DEADLINE (München, 2026-12-09; the operator:
"idle gaps between jobs", then "B").

At EMBED_STREAM_S the call drained its window, wrote its last batch, closed
its pool and returned, and the next call selected, read and cut a new group
before its first request: the card idle at every boundary, every 2 minutes.
With `may_go_on` the deadline is a rollover: the window's "embedded" line is
said and the stream keeps its window full; it ends when `may_go_on` is false.
"""
import threading
import time

from app.engines import collections as collections_mod
from app.store import db
from app.node import worker
from app.node import worker_embed


def _seed(con, n):
    for i in range(n):
        con.execute("INSERT INTO documents(uid,source,native_id,path,lang,in_scope,"
                    "rdf_done,fts_done,embed_done,chunks) VALUES(?,?,?,?,?,1,1,1,0,1)",
                    (f"gutenberg:{i}", "gutenberg", str(i), f"/x/{i}", "en"))
    con.commit()


def _setup(monkeypatch, n):
    c = collections_mod.default_collection()
    con = db.connect(c)
    _seed(con, n)
    scope = db.get_scope(con); scope["embed_mode"] = "all"; db.set_scope(con, scope)
    recipe = collections_mod.EmbedRecipe(url="u", api="openai", model="m", dtype="f16",
                                         ctx=512, concurrency=3)
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, col: [{"text": "t", "tokens": 1}])
    monkeypatch.setattr(worker.config, "EMBED_STREAM_S", 0.2)
    lock = threading.Lock()
    state = {"upserts": 0}

    def fake_upsert(native_id, lang, chunks, collection, lock_con=None, **kw):
        time.sleep(0.01)
        with lock:
            state["upserts"] += 1
        return 1
    monkeypatch.setattr(worker.embeddings, "upsert_book", fake_upsert)
    said: list[str] = []
    real = db.log_event

    def log_event(con_, level, stage, msg, *a, **k):
        if stage == "embed" and str(msg).startswith("embedded "):
            said.append(str(msg))
        return real(con_, level, stage, msg, *a, **k)
    monkeypatch.setattr(worker.db, "log_event", log_event)
    return c, con, recipe, state, said


def _done(con) -> int:
    return con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0]


def test_the_stream_goes_on_across_its_deadline_while_the_producer_may(isolated_config, monkeypatch):
    c, con, recipe, state, said = _setup(monkeypatch, 150)
    asked = []

    def may_go_on():
        asked.append(1)
        return True
    t0 = time.time()
    assert worker_embed._embed_parallel(con, c, recipe, may_go_on=may_go_on) is True
    took = time.time() - t0
    assert _done(con) == 150, "one call embeds every candidate, across its deadline"
    assert took > 0.4 and len(asked) >= 2, f"it rolled over ({len(asked)} rollovers in {took:.2f} s)"
    assert len(said) >= 2, f"each window says its line ({said})"
    assert sum(int(s.split()[1]) for s in said) == 150, "the windows' counts add up to the stream's"


def test_the_stream_ends_at_a_rollover_the_producer_refuses(isolated_config, monkeypatch):
    c, con, recipe, state, said = _setup(monkeypatch, 150)
    assert worker_embed._embed_parallel(con, c, recipe, may_go_on=lambda: False) is True
    done = _done(con)
    assert 0 < done < 150, f"the deadline ended it ({done} of 150)"
    assert state["upserts"] == done, "what was in flight finished and was marked; nothing half-done"


def test_without_may_go_on_the_deadline_ends_the_call_as_before(isolated_config, monkeypatch):
    c, con, recipe, state, said = _setup(monkeypatch, 150)
    assert worker_embed._embed_parallel(con, c, recipe) is True
    assert 0 < _done(con) < 150
