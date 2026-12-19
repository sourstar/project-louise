"""THE NODE'S CONTROL HAS ITS OWN HOME (operator, 2026-11-28, choice A):
the query log, the node-wide events and the worker's published samples are
in state/node.sqlite, never in the first collection's manifest; the query
log is copied out of the manifests once, all or nothing."""
import json
import sqlite3
from contextlib import closing

from app.store import db, node_state


def _manifest(path, rows):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE query_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, endpoint TEXT, "
                "query TEXT, mode TEXT, k INTEGER, t_catalog REAL, t_fts REAL, t_dense REAL, t_rerank REAL, "
                "t_llm REAL, total_ms REAL, n_results INTEGER, books TEXT)")
    for ts, q in rows:
        con.execute("INSERT INTO query_log(ts,endpoint,query,mode,k) VALUES(?,?,?,?,?)", (ts, "ask", q, "hybrid", 10))
    con.commit()
    return con


def test_the_log_is_copied_once_from_every_manifest_in_time_order(isolated_config, tmp_path):
    a = _manifest(tmp_path / "a.sqlite", [(30, "terza"), (10, "prima")])
    b = _manifest(tmp_path / "b.sqlite", [(20, "seconda")])
    with closing(node_state.connect()) as node:
        db.log_query(node, "ask", "nuova", "hybrid", 10, {}, 0, [])     # asked after the deploy, before the boot
        assert node_state.adopt_query_log(node, [a, b]) == 3
        got = [q for (q,) in node.execute("SELECT query FROM query_log ORDER BY ts, id")]
        assert got[:3] == ["prima", "seconda", "terza"] and "nuova" in got
        moved = json.loads(db.get_control(node, node_state.QUERY_LOG_MOVED_KEY))
        assert moved["rows"] == 3
        assert node_state.adopt_query_log(node, [a, b]) is None, "once"
        assert node.execute("SELECT COUNT(*) FROM query_log").fetchone()[0] == 4
    assert a.execute("SELECT COUNT(*) FROM query_log").fetchone()[0] == 2, "the manifests keep their rows"


def test_a_manifest_that_cannot_be_read_moves_nothing_and_marks_nothing(isolated_config, tmp_path):
    a = _manifest(tmp_path / "a.sqlite", [(10, "prima")])
    with closing(node_state.connect()) as node:
        assert node_state.adopt_query_log(node, [a, None]) is None
        assert node.execute("SELECT COUNT(*) FROM query_log").fetchone()[0] == 0
        assert db.get_control(node, node_state.QUERY_LOG_MOVED_KEY) is None
        assert node_state.adopt_query_log(node, [a]) == 1, "the next boot, every manifest read"


def test_the_worker_s_samples_are_read_from_the_node_s_file(isolated_config):
    with closing(db.control()) as con:
        db.publish_worker_stats(con, {"gutenberg": {"in_flight": 2}})
    ro = db.read_only_control()
    try:
        assert db.read_worker_stats(ro)[0] == {"gutenberg": {"in_flight": 2}}
    finally:
        ro.close()
    from app.surfaces import web
    from app.node import collection_card
    assert collection_card._worker_stats() == {"gutenberg": {"in_flight": 2}}


def test_a_model_pin_s_line_is_written_to_the_node_s_file_and_opens_no_manifest(isolated_config, monkeypatch):
    """The last writer of node lines that still went through the first
    collection's manifest (app/engines/model_pins.py `_publish`, until 2026-12-18:
    the pins, and through `node_event` the card's and the resident set's
    lines): it took that collection's write lock for a line about the node,
    and under a root whose first collection held nothing yet it MADE the
    manifest."""
    from app.engines import collections as collections_mod, model_pins
    opened: list = []
    real = db.connect
    monkeypatch.setattr(db, "connect", lambda *a, **k: (opened.append(a), real(*a, **k))[1])
    before = {c.name: c.manifest_path.exists() for c in collections_mod.load_all()}
    model_pins._publish("warn", "pin: restore of bge-m3 failed (1st attempt)")
    assert opened == [], "no collection's manifest is opened for a node line"
    assert {c.name: c.manifest_path.exists() for c in collections_mod.load_all()} == before
    ro = db.read_only_control()
    try:
        rows = [tuple(r) for r in ro.execute("SELECT level, stage, message FROM events")]
    finally:
        ro.close()
    assert rows == [("warn", "models", "pin: restore of bge-m3 failed (1st attempt)")]


def test_the_pin_writer_s_thread_writes_the_node_s_file(isolated_config):
    """Through the queue, as the worker's pins say it (`_queued`)."""
    import time
    from app.engines import model_pins
    model_pins._queued("info", "pin: one")
    deadline = time.time() + 5
    while model_pins._writer is not None and time.time() < deadline:
        time.sleep(0.05)
    ro = db.read_only_control()
    try:
        assert [r[0] for r in ro.execute("SELECT message FROM events WHERE stage='models'")] == ["pin: one"]
    finally:
        ro.close()


def test_the_node_s_lines_are_read_newest_first_by_stage_window_and_name(isolated_config):
    """`db.node_lines`, the one reader of the node's lines."""
    with closing(db.control()) as con:
        for ts, stage, message in [(100, "models", "card: unloaded qwen"), (200, "sched", "embed — a: 100%"),
                                   (300, "models", "cold start: qwen loaded in 41.0 s"),
                                   (400, "models", "pin: bge-m3 held")]:
            con.execute("INSERT INTO events(ts,level,stage,message) VALUES(?,?,?,?)", (ts, "info", stage, message))
    assert [m for _t, _l, m in db.node_lines("models")] == ["pin: bge-m3 held", "cold start: qwen loaded in 41.0 s",
                                                            "card: unloaded qwen"]
    assert [t for t, _l, _m in db.node_lines("models", since=300, until=400)] == [400, 300]
    assert db.node_lines("models", until=350, naming="qwen", limit=1) == [(300, "info", "cold start: qwen loaded in 41.0 s")]
    assert db.node_lines("sched") == [(200, "info", "embed — a: 100%")]
    assert db.node_lines("chat") == []
