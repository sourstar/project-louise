"""P1 of the EUR-Lex review (2026-11-21): a deferral of the parse pool — the
large lane or the pool's memory (`MemoryWait`), a memory kill's hold
(`MemoryKilled`), a batch stopped at a part boundary (`Stopped`) — on the
SELECTED row of an rdf or fts batch was written onto the document as
`error=…, retries=1` by `worker._execute_step`, which never asked
`transient_failure`: the large acts went out of every selection. A deferral
leaves the row pending and untouched; and it costs that row alone, never the
batch's other rows (a large act deferred round after round would otherwise
hold its collection's stage back for as long as the lane is busy)."""
from __future__ import annotations

import pytest

from tests.test_fts_batching import _discovered

from app.engines import parallel
from app.node import worker
from app.node import worker_embed
from app.node import worker_fts
from app.node import worker_rdf
from app.node import worker_deferrals
from app.node import worker_shared

DEFER = (False, {"type": "MemoryWait", "msg": "no room for a 3.9 GB parse within 120 s"})
STOPPED = (False, {"type": "Stopped", "msg": "its batch was stopped"})


def _state(con, uid):
    return tuple(con.execute("SELECT error, retries, rdf_done, fts_done FROM documents WHERE uid=?",
                             (uid,)).fetchone())


def _patch(monkeypatch, stage, answer):
    """The pool's answer per row, `answer(row) -> (ok, value) | None` (None:
    the real parse)."""
    if stage == "rdf":
        real = parallel.metadata_for_rows

        def meta(collection, rows):
            got = real(collection, rows)
            return [answer(r) or g for r, g in zip(rows, got)]
        monkeypatch.setattr(parallel, "metadata_for_rows", meta)
    else:
        real = parallel.fts_for_rows

        def fts(collection, rows, *, names):
            got = real(collection, rows, names=names)
            return [answer(r) or g for r, g in zip(rows, got)]
        monkeypatch.setattr(parallel, "fts_for_rows", fts)


def _setup(tmp_path, stage):
    c, con = _discovered(tmp_path)
    if stage == "rdf":
        con.execute("UPDATE documents SET rdf_done=0, fts_done=0")
        con.commit()
    return c, con, con.execute("SELECT * FROM documents ORDER BY rowid LIMIT 1").fetchone()


@pytest.mark.parametrize("why", [DEFER, STOPPED], ids=["MemoryWait", "Stopped"])
@pytest.mark.parametrize("stage", ["fts", "rdf"])
def test_a_deferral_of_the_whole_batch_writes_nothing_on_the_document(stage, why, tmp_path, monkeypatch,
                                                                      isolated_config):
    """The reviewer's repro: every row of the batch deferred. Before: the
    selected row was left `error='fts: no room for a 3.9 GB parse within
    120 s', retries=1`, out of every selection."""
    c, con, row = _setup(tmp_path, stage)
    before = _state(con, row["uid"])
    _patch(monkeypatch, stage, lambda r: why)
    assert worker._execute_step(con, c, stage, row) is False, "a deferral, not an attempt"
    assert _state(con, row["uid"]) == before, "the row untouched: no error, no retry, no mark"
    assert getattr(worker._deferral, "memory", False) is (why is DEFER)


@pytest.mark.parametrize("stage", ["fts", "rdf"])
def test_a_deferred_selected_row_costs_itself_never_its_batch(stage, tmp_path, monkeypatch, isolated_config):
    c, con, row = _setup(tmp_path, stage)
    peers = [r["uid"] for r in con.execute("SELECT uid FROM documents WHERE uid<>?", (row["uid"],))]
    assert peers, "the fixture has peers"
    before = _state(con, row["uid"])
    deferring = {row["uid"]}
    _patch(monkeypatch, stage, lambda r: DEFER if r["uid"] in deferring else None)
    assert worker._execute_step(con, c, stage, row) is True, "its peers were written: progress"
    assert _state(con, row["uid"]) == before, "the deferred row left pending, untouched"
    col = 2 if stage == "rdf" else 3
    assert all(_state(con, u)[col] == 1 and _state(con, u)[0] is None for u in peers), \
        f"every peer {stage}-done: {[_state(con, u) for u in peers]}"
    # and its own turn comes again, and it goes through once the pool takes it
    deferring.clear()
    again = con.execute("SELECT * FROM documents WHERE uid=?", (row["uid"],)).fetchone()
    assert worker._execute_step(con, c, stage, again) is True
    assert _state(con, row["uid"])[col] == 1


@pytest.mark.parametrize("stage,where", [("rdf", "_rdf_one"), ("fts", "index_books"), ("fts", "marks")])
def test_the_leads_failure_is_recorded_on_the_lead_never_on_the_deferred_row(stage, where, tmp_path, monkeypatch,
                                                                             isolated_config):
    """The EUR-Lex5 review's probe (defect 2): the selected row deferred, a
    peer leading, and the lead's work raising — its own `_rdf_one`, the
    batch's `fts.index_books`, the marks. `_execute_step`'s error path wrote
    the failure onto the SELECTED row's uid: the deferred row ended ("rdf:
    lead's own failure", 1, 0, 0), out of every selection, and the failing
    lead untouched."""
    c, con, row = _setup(tmp_path, stage)
    before = _state(con, row["uid"])
    batch: list = []
    if stage == "rdf":
        real = parallel.metadata_for_rows

        def meta(collection, rows):
            batch[:] = [r["uid"] for r in rows]
            got = real(collection, rows)
            return [DEFER if r["uid"] == row["uid"] else g for r, g in zip(rows, got)]
        monkeypatch.setattr(parallel, "metadata_for_rows", meta)
        real_one = worker_rdf._rdf_one

        def rdf_one(con_, r, *a, **kw):
            if r["uid"] == batch[1]:
                raise RuntimeError("lead's own failure")
            return real_one(con_, r, *a, **kw)
        monkeypatch.setattr(worker_rdf, "_rdf_one", rdf_one)
    else:
        real = parallel.fts_for_rows

        def fts_rows(collection, rows, *, names):
            batch[:] = [r["uid"] for r in rows]
            got = real(collection, rows, names=names)
            return [DEFER if r["uid"] == row["uid"] else g for r, g in zip(rows, got)]
        monkeypatch.setattr(parallel, "fts_for_rows", fts_rows)

        def fail(*a, **kw):
            raise RuntimeError("lead's own failure")
        if where == "index_books":
            monkeypatch.setattr(worker.fts, "index_books", fail)
        else:
            monkeypatch.setattr(worker_fts, "_mark_indexed_many", fail)
    assert worker._execute_step(con, c, stage, row) is True, "an attempt: its failure recorded"
    lead = batch[1]
    assert lead != row["uid"]
    assert _state(con, row["uid"]) == before, "the deferred row stays deferred: no error, its retries unchanged"
    err, retries, rdf_done, fts_done = _state(con, lead)
    assert err == f"{stage}: lead's own failure" and retries == 1, "the failure is the lead's"
    assert (rdf_done if stage == "rdf" else fts_done) == 0
    assert all(_state(con, u)[0] is None for u in batch[2:]), "no other row blamed"


@pytest.mark.parametrize("stage", ["rdf", "fts"])
def test_a_deferred_large_head_never_makes_the_round_wait_on_the_lane(stage, tmp_path, monkeypatch,
                                                                      isolated_config):
    """Defect 3 of the EUR-Lex5 review: the deferred large row stays pending,
    so each round selects it first again (`_RDF_PENDING`, `_FTS_FRESH`), part
    0 with nothing in flight, and `_take_lane(wait=True)` held the whole round
    LARGE_WAIT_S while other large parses held the lane. Now its first round
    waits once, bounded, as before; every round after asks the lane without a
    wait, and the peer behind it leads and is written at once."""
    import time

    from app.store import config, db
    from app.node import scheduled_checks
    from tests.test_parallel_large_lane import BIG, K, _Pool
    c, con, _row = _setup(tmp_path, stage)
    monkeypatch.setattr(config, "PARSE_PROCESSES", 4)
    monkeypatch.setattr(parallel, "pool", lambda: _Pool())
    # _Pool runs a child's task (`_compute_heavy`) in THIS process: its
    # give-back (gc.collect + malloc_trim above TRIM_ABOVE_BYTES) is a child's,
    # on a part's heap. Here it would collect the test process's — ~1.7 GB
    # resident late in the whole suite, ~0.1-0.2 s a round — and the round's
    # timing below would measure the suite's heap, not the lane's wait
    monkeypatch.setattr(parallel, "_give_back", lambda: None)
    monkeypatch.setattr(parallel, "peak_per_byte", lambda collection: K)
    monkeypatch.setattr(scheduled_checks, "cgroup_memory", lambda cgroup=None: None)
    monkeypatch.setattr(parallel, "LARGE_WAIT_S", 0.5)
    monkeypatch.setattr(parallel, "WAIT_SLICE_S", 0.02)
    monkeypatch.setattr(worker_rdf, "batch_docs", lambda collection, stage_, default: 2)
    monkeypatch.setattr(worker_shared, "fts_sizes", lambda collection: (2, 10 ** 9))
    asked: list = []
    real = parallel._take_lane

    def take(peak, *, wait, until):
        t0 = time.monotonic()
        got = real(peak, wait=wait, until=until)
        asked.append((wait, time.monotonic() - t0))
        return got
    monkeypatch.setattr(parallel, "_take_lane", take)
    scope = db.get_scope(con)
    selected, head = worker_embed._next_book(con, scope, embed_allowed=False, collection=c)
    assert selected == stage
    con.execute("UPDATE documents SET size=? WHERE uid=?", (BIG, head["uid"]))
    con.commit()
    before = _state(con, head["uid"])
    col = 2 if stage == "rdf" else 3
    with parallel.all_lanes_held():                  # other collections' large parses hold every lane
        for n in (1, 2):
            selected, row = worker_embed._next_book(con, scope, embed_allowed=False, collection=c)
            assert (selected, row["uid"]) == (stage, head["uid"]), "still pending, untouched: selected again"
            assert worker._execute_step(con, c, stage, row) is True, "its peer led and was written"
            assert len(asked) == n
            done = [u for (u,) in con.execute("SELECT uid FROM documents WHERE uid<>?", (head["uid"],))
                    if _state(con, u)[col] == 1]
            assert len(done) == n, f"round {n}: the peer behind it written"
    assert asked[0][0] is True and asked[0][1] >= 0.5, "a fresh large row waits once, bounded, as before"
    # WHAT IS CLAIMED, MEASURED (München, 9dffbf1's staging: the round's wall
    # time, 1.21 s against 0.5, on a node embedding beside the tests): the
    # second round ASKED the lane without waiting, and the ask took less than
    # LARGE_WAIT_S — a wait would have taken all of it. The round's own wall
    # time (the peer's parse, the writes) is the runner's load, not the lane's
    assert asked[1][0] is False, f"deferred: asked, never waited for ({asked})"
    assert asked[1][1] < parallel.LARGE_WAIT_S, f"the second round did not wait LARGE_WAIT_S ({asked})"
    assert _state(con, head["uid"]) == before, "the deferred head left pending, untouched"


def test_a_row_deferred_round_after_round_is_said_once_a_wait(tmp_path, monkeypatch, isolated_config):
    """Defect 3's consequence: a deferred row alone in its batch is asked
    again every WORKER_IDLE_SLEEP, no longer once per LARGE_WAIT_S. Its
    deferral is said at the cadence the wait gave it, not every few seconds
    into the event log's last 5,000 lines."""
    c, con, row = _setup(tmp_path, "fts")
    _patch(monkeypatch, "fts", lambda r: DEFER)

    def said():
        return con.execute("SELECT COUNT(*) FROM events WHERE level='warn' AND doc_uid=? "
                           "AND message LIKE 'fts deferred%'", (row["uid"],)).fetchone()[0]
    for _ in range(3):
        assert worker._execute_step(con, c, "fts", row) is False
    assert said() == 1, "the same deferral, said once"
    monkeypatch.setattr(parallel, "LARGE_WAIT_S", 0.0)
    assert worker._execute_step(con, c, "fts", row) is False
    assert said() == 2, "said again once LARGE_WAIT_S has passed"


def test_a_memory_kill_is_held_and_never_written_on_the_document(tmp_path, monkeypatch, isolated_config):
    """The operator's rule of 2026-11-19 (#779): the first memory kill is not
    computed again; the worker's hold is written by its handler. The row it
    was parsing is not the document's fault: nothing is written on it."""
    c, con, row = _setup(tmp_path, "fts")
    before = _state(con, row["uid"])

    def killed(collection, rows, *, names):
        raise parallel.MemoryKilled(3, 4, "fts of alpha")
    monkeypatch.setattr(parallel, "fts_for_rows", killed)
    assert worker._execute_step(con, c, "fts", row) is False
    assert _state(con, row["uid"]) == before
    assert worker_deferrals.transient_failure(parallel.MemoryKilled(3, 4, "x"))


def test_a_rows_deferral_after_a_kill_says_first_what_the_row_was_to_it(tmp_path, monkeypatch, isolated_config):
    """The lessons of EUR-Lex5.next, row A5: the kill's words fell on every
    row in flight, and the two units that carried them were bystanders of
    256 MiB each. Each row's line says what THAT row was: the one whose
    process was killed, or a bystander."""
    from app.engines import oom_hold
    c, con, row = _setup(tmp_path, "fts")

    def line():
        return con.execute("SELECT message FROM events WHERE level='warn' AND doc_uid=? ORDER BY id DESC "
                           "LIMIT 1", (row["uid"],)).fetchone()[0]

    def killed(collection, rows, *, names):
        raise parallel.MemoryKilled(3, 4, "fts of alpha")
    monkeypatch.setattr(parallel, "fts_for_rows", killed)
    part = {"collection": "alpha", "kind": "fts", "rows": 1, "bytes": 300 * 2 ** 20, "estimated_peak": 0,
            "uids": [["another-document", 300 * 2 ** 20]], "large": True}
    monkeypatch.setattr(oom_hold, "_victim", {"certain": True, "pid": 4242, "part": part, "others_killed": 0})
    assert worker._execute_step(con, c, "fts", row) is False
    assert line().startswith("fts deferred — this document is a bystander"), line()
    assert "pid 4242" in line() and "another-document" in line() and "will be retried" in line()

    part["uids"] = [[row["uid"], 300 * 2 ** 20]]
    assert worker._execute_step(con, c, "fts", row) is False
    assert line().startswith("fts deferred — THIS document is in the part whose process was killed"), line()

    monkeypatch.setattr(oom_hold, "_victim", None)
    assert worker._execute_step(con, c, "fts", row) is False
    assert line().startswith("fts deferred — which document the killed process held is not known"), line()


@pytest.mark.parametrize("why", ["stop", "mode"])
def test_the_rounds_parse_stops_with_the_worker_and_a_direct_call_does_not(why, tmp_path, monkeypatch,
                                                                        isolated_config):
    """P7: in the worker's rounds (`_execute_step`) the stage's parse
    honours the worker's stop and a mode holding parsing at its next part
    boundary — a deferral, the row untouched. A direct caller of a stage
    (`hold deposit add` indexing its document) is not one of the rounds:
    its parse runs to its end, as before."""
    import threading
    c, con, row = _setup(tmp_path, "fts")
    before = _state(con, row["uid"])
    event = threading.Event()
    monkeypatch.setattr(worker_shared, "_stop" if why == "stop" else "_acquire_only", event)
    event.set()
    assert worker._execute_step(con, c, "fts", row) is False
    assert _state(con, row["uid"]) == before, "stopped before it parsed: nothing written"
    worker_fts.stage_fts(con, row, c)                      # a deposit's call, the event still set
    if con.in_transaction:
        con.execute("COMMIT")
    assert _state(con, row["uid"])[3] == 1, "a direct call is not stopped"


def test_a_too_large_document_is_still_its_error(tmp_path, monkeypatch, isolated_config):
    """`TooLarge` is not a deferral: past the most the worker can ever give,
    a person must see it (app/engines/parallel.py `never_fits`)."""
    c, con, row = _setup(tmp_path, "fts")
    _patch(monkeypatch, "fts", lambda r: (False, {"type": "TooLarge", "msg": "estimated at 24.0 GB"}))
    assert worker._execute_step(con, c, "fts", row) is True
    err, retries, _rdf, fts_done = _state(con, row["uid"])
    assert "TooLarge" in err and retries == 1 and fts_done == 0
