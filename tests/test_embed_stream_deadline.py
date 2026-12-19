"""THE STREAM IS COUNTED FROM ITS FIRST GROUP READY, AND THE GROUP'S
PREPARATION NEVER WAITS FOR THE PARSE POOL (2026-12-03, live 17:21Z).

After the sixth hold's release the GPU sat idle: pubmed's 128 and wikidata's
130 documents were announced, the batch ended ~5 min later with "0 texts in 0
request(s)" and no line of what became of them, and the same batch was asked
again. Their preparation (`prepared`, the parse pool cutting the group) had
waited for the pool's room behind other parts for longer than the stream's
EMBED_STREAM_S, which was counted from BEFORE it: `refill` then found the
deadline past and submitted nothing. Now the stream is counted from the first
group ready, and the preparation asks the pool without waiting — what it
cannot take at once, each document's thread cuts itself, as before the pool
cut anything."""
import time

import pytest

from app.store import config
from app.engines import embeddings, parallel
from app.node import worker_embed
from tests.test_embed_producers import RECIPE, _collection, _feed_once
from tests.test_parallel_large_lane import (  # noqa: F401 — fake_compute is a fixture
    GB,
    _cgroup,
    _coll,
    _HeldPool,
    _rows,
    fake_compute,
)


def _short_rows(tmp_path, monkeypatch):
    c, con = _collection(tmp_path)
    con.execute("UPDATE documents SET chunks = 1")
    con.commit()
    rows = _feed_once(monkeypatch, con)
    monkeypatch.setattr(embeddings, "upsert_book", lambda *a, **k: 1)
    return c, con, rows


def _done(con) -> int:
    return con.execute("SELECT COUNT(*) FROM documents WHERE embed_done=1").fetchone()[0]


def test_a_preparation_longer_than_the_stream_still_has_its_group_embedded(tmp_path, monkeypatch):
    c, con, rows = _short_rows(tmp_path, monkeypatch)
    monkeypatch.setattr(config, "EMBED_STREAM_S", 0.2)
    asked: list[bool] = []

    def chunks_for_rows(collection, rows_, *, wait_for_room=True):
        asked.append(wait_for_room)
        time.sleep(0.5)                                   # longer than the stream
        return [(True, [{"text": "x"}])] * len(rows_)
    monkeypatch.setattr(parallel, "chunks_for_rows", chunks_for_rows)
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: pytest.fail("the pool had cut it"))
    assert worker_embed._embed_parallel(con, c, RECIPE, slots=2) is True
    assert _done(con) == len(rows) == 3, "the group is submitted however long its preparation took"
    assert asked == [False], "the preparation asks the pool without waiting"


def test_what_the_pool_cannot_take_at_once_each_thread_cuts_itself(tmp_path, monkeypatch):
    c, con, rows = _short_rows(tmp_path, monkeypatch)
    monkeypatch.setattr(parallel, "chunks_for_rows", lambda collection, rows_, *, wait_for_room=True: [
        (False, {"type": "MemoryWait", "msg": "no room in the parse pool's memory"})] * len(rows_))
    here: list[str] = []
    monkeypatch.setattr(worker_embed, "_load_chunks", lambda row, collection: here.append(row["uid"]) or [{"text": "x"}])
    assert worker_embed._embed_parallel(con, c, RECIPE, slots=2) is True
    assert sorted(here) == sorted(r["uid"] for r in rows) and _done(con) == 3


def test_a_part_asked_without_waiting_is_deferred_at_once_and_noted_nowhere(fake_compute, monkeypatch):  # noqa: F811
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: 16 * GB)
    monkeypatch.setattr(parallel, "LARGE_WAIT_S", 30.0)
    monkeypatch.setattr(parallel, "_deferred_rows", type(parallel._deferred_rows)())
    monkeypatch.setattr(parallel, "_in_process", lambda *a: pytest.fail("parsed in the main process"))
    recycled: list = []
    monkeypatch.setattr(parallel, "recycle_for_room", lambda *a, **k: recycled.append(a) or 0)
    _cgroup(monkeypatch, used=int(20 * GB))               # 20 + 1.1 > 0.85 x 24 GiB: no room
    rows = _rows([10, 10])
    t0 = time.monotonic()
    got = parallel.compute("chunks", _coll(k=False), rows, wait_for_room=False)
    assert time.monotonic() - t0 < 5.0, "not waited for (LARGE_WAIT_S is 30 s)"
    assert [ok for ok, _ in got] == [False, False] and {v["type"] for _, v in got} == {"MemoryWait"}
    assert "asked without waiting" in got[0][1]["msg"]
    assert not parallel.deferred_before(_coll(k=False), rows), "not noted: a later ask still waits"
    assert recycled == [], "the children's keep is not stopped for an optimisation's ask"
    assert pool.reserved_at_submit == [] and parallel.reserved() == 0
    # the same ask, waited for: deferred after its wait, noted, the keep stopped
    monkeypatch.setattr(parallel, "LARGE_WAIT_S", 0.05)
    got = parallel.compute("chunks", _coll(k=False), rows)
    assert {v["type"] for _, v in got} == {"MemoryWait"} and "within" in got[0][1]["msg"]
    assert parallel.deferred_before(_coll(k=False), rows) and len(recycled) == 1
