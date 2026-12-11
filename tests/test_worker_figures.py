"""The worker's picture pass (4c; Architecture's conditions, 2026-12-11): an
origin-only collection whose file's `kinds` holds "figures" has its pictures
fetched in its acquisition thread right after its notice pass — only when a
snapshot is not walked to the end, bounded so it yields before the next
notice pass is due, stopped by the tick turning off, and never the
acquisition pass's failure."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from app import worker
from app.hold import codex as cx
from app.rage import figure_fetch as ff
from tests.hold.test_codex_document_instruction import _v11
from tests.hold.test_origin_only import _v15


def _col(kinds=("records", "vectors", "figures"), codex=None):
    return SimpleNamespace(name="louvre", plugin="louvre", kinds=kinds,
                           codex=codex or cx.from_dict(_v15()))


class _Con:
    def __init__(self):
        self.events = []


@pytest.fixture
def logged(monkeypatch):
    out = []
    monkeypatch.setattr(worker.db, "log_event", lambda con, level, stage, msg: out.append((level, stage, msg)))
    return out


def test_only_an_origin_only_collection_ticked_holds_pictures_from_the_origin():
    assert worker._holds_origin_figures(_col())
    assert not worker._holds_origin_figures(_col(kinds=("records", "vectors")))
    assert not worker._holds_origin_figures(_col(codex=cx.from_dict(_v11()))), "carried: its members"
    assert not worker._holds_origin_figures(None)


def test_the_slice_ends_before_the_next_notice_pass_is_due(monkeypatch):
    monkeypatch.setattr(worker.config, "DISCOVER_INTERVAL_MIN", 360)
    assert worker._figure_slice_s(1000.0, now=1000.0 + 600) == 360 * 60 - worker.FIGURE_SLICE_MARGIN_S - 600
    assert worker._figure_slice_s(1000.0, now=1000.0 + 360 * 60) == worker.FIGURE_SLICE_MIN_S
    monkeypatch.setattr(worker.config, "DISCOVER_INTERVAL_MIN", 0)
    assert worker._figure_slice_s(1000.0, now=5000.0) == worker.FIGURE_SLICE_S


def test_the_pass_runs_bounded_when_due_and_says_what_it_did(monkeypatch, logged):
    seen = {}

    def fetch(c, codex, **kw):
        seen.update(kw)
        return ff.Result(fetched=2, bytes=20, yielded=True)
    monkeypatch.setattr(ff, "due", lambda root, name: True)
    monkeypatch.setattr(ff, "fetch", fetch)
    monkeypatch.setattr(worker.config, "DISCOVER_INTERVAL_MIN", 360)
    stop = threading.Event()
    worker._figure_pass(_Con(), _col(), stop, started=__import__("time").time())
    assert 0 < seen["bound_s"] <= 360 * 60
    assert not seen["stop"].is_set()
    worker._figures_off_event("louvre").set()
    try:
        assert seen["stop"].is_set(), "unticking stops the pass"
    finally:
        worker._figures_off_event("louvre").clear()
    assert logged and logged[-1][0] == "info" and "fetched=2" in logged[-1][2]


def test_nothing_runs_when_not_due_or_not_ticked(monkeypatch, logged):
    called = []
    monkeypatch.setattr(ff, "fetch", lambda *a, **k: called.append(1))
    monkeypatch.setattr(ff, "due", lambda root, name: False)
    worker._figure_pass(_Con(), _col(), threading.Event(), started=0.0)
    monkeypatch.setattr(ff, "due", lambda root, name: True)
    worker._figure_pass(_Con(), _col(kinds=("records",)), threading.Event(), started=0.0)
    assert called == [] and logged == []


def test_a_deferral_or_a_crash_is_logged_never_raised(monkeypatch, logged):
    monkeypatch.setattr(ff, "due", lambda root, name: True)
    monkeypatch.setattr(ff, "fetch", lambda *a, **k: ff.Result(deferred="the origin refused us (403)"))
    worker._figure_pass(_Con(), _col(), threading.Event(), started=0.0)
    assert logged[-1][0] == "warn" and "louvre" in logged[-1][2] and "deferred" in logged[-1][2]

    def boom(*a, **k):
        raise RuntimeError("a bug")
    monkeypatch.setattr(ff, "fetch", boom)
    worker._figure_pass(_Con(), _col(), threading.Event(), started=0.0)
    assert logged[-1][0] == "warn" and "cursor is kept" in logged[-1][2]


def test_the_tick_turning_off_stops_a_pass_and_on_asks_a_fetch(logged):
    assert worker._apply_figures_switch(_Con(), _col(kinds=("records",))) is False
    assert worker._figures_off_event("louvre").is_set()
    assert worker._apply_figures_switch(_Con(), _col()) is True
    assert not worker._figures_off_event("louvre").is_set()
    assert "turned on" in logged[-1][2]


def test_an_any_stop_ends_the_fetchers_waits():
    stop_ev = threading.Event()
    wait = ff._waiter(worker._AnyStop(stop_ev))
    t = threading.Timer(0.2, stop_ev.set)
    t.start()
    import time
    t0 = time.monotonic()
    wait(30.0)
    assert time.monotonic() - t0 < 5.0


def test_a_peer_is_never_asked_for_an_origin_only_picture(tmp_path):
    """Architecture's condition (a), and B1 on 4c: "figures" in an origin-only
    collection's kinds means fetched from the origin. Even a snapshot that
    DOES list a figures member gets no figures member asked of a peer
    (`holdings.wanted`, the one place the rule is made); a collection whose
    figures are carried still gets them."""
    import dataclasses
    from app.hold import snapshot as sn
    from app.share import holdings
    from tests.share.test_holdings import a_snapshot
    _d, snap, _data = a_snapshot(tmp_path)
    snap = dataclasses.replace(snap, figures=(sn.FiguresShard(slice="year=2023", n=1, root="sha256:" + "33" * 32,
                                                              figures=2, bytes=10),))
    kinds = ("records", "vectors", "figures")
    origin_only = cx.from_dict(_v15())
    asked = [m.name for m in holdings.wanted(snap, slices="all", kinds=kinds, codex=origin_only)]
    assert not any(holdings.kind_of(n) == "figures" for n in asked)
    assert asked == [m.name for m in holdings.wanted(snap, slices="all", kinds=("records", "vectors"),
                                                     codex=origin_only)]
    carried = [m.name for m in holdings.wanted(snap, slices="all", kinds=kinds, codex=cx.from_dict(_v11()))]
    assert "figures-year=2023" in carried, "the test's figures member is real: a carried Codex fetches it"


def test_an_acquisition_asked_mid_slice_ends_it_at_the_next_picture_and_then_runs(monkeypatch, logged):
    """Architecture's B1 on 4c: the slice runs in the acquisition thread, and
    `_acquire` used to return silently beside it — a discovery, a file edit or
    a claim retry asking a fetch then waited 360 min. Now the slice ends at its
    next picture (its cursor kept by the fetch's own `finally`) and the fetch
    asked is re-armed, started once the thread is gone."""
    from app.acquire.specs import LOUVRE_SPEC
    col = SimpleNamespace(**vars(_col()), acquire_enabled=True, profile="full")
    in_slice, ended = threading.Event(), threading.Event()

    def fetch(c, codex, **kw):
        in_slice.set()
        while not kw["stop"].is_set():
            __import__("time").sleep(0.01)
        return ff.Result(fetched=1, stopped=True)
    monkeypatch.setattr(ff, "due", lambda root, name: True)
    monkeypatch.setattr(ff, "fetch", fetch)
    monkeypatch.setitem(worker.ACQUIRE_REGISTRY, "louvre", LOUVRE_SPEC)
    monkeypatch.setattr(worker, "_is_frozen", lambda name: False)
    started = []
    monkeypatch.setattr(worker, "_acquire_worker", lambda *a: started.append(a))

    def slice_thread():
        worker._figure_pass(_Con(), col, threading.Event(), started=__import__("time").time())
        ended.set()
    t = threading.Thread(target=slice_thread)
    monkeypatch.setitem(worker._acquire_threads, "louvre", t)
    try:
        t.start()
        assert in_slice.wait(5.0)
        worker._acquire(_Con(), col, "its file changed")
        assert ended.wait(5.0), "the slice ended at its next picture"
        t.join(5.0)
        assert "louvre" in worker._paused_aborts and started == [], "re-armed, not started beside it"
        assert "acquisition asked meanwhile" in logged[-1][2]
        asked = []
        monkeypatch.setattr(worker, "_discover", lambda con, c, why: asked.append(why))
        worker._rearm_paused_aborts([col], {}, pipeline=False, cons={"louvre": _Con()}, known=[col])
        assert asked == ["its file changed"], "the asked fetch runs once the thread is gone"
    finally:
        worker._in_figure_slice.discard("louvre")
        worker._paused_aborts.discard("louvre")
        worker._rearm_reason.pop("louvre", None)
        worker._figure_yield_event("louvre").clear()


def test_a_shelve_or_a_box_move_stops_the_slice(monkeypatch, logged):
    """B3: the slice's stop is the acquisition thread's, `_gone_event` in it —
    a retirement ends it at its next picture (the store left whole:
    the fetch's own test of a retirement mid-pass)."""
    seen = {}
    monkeypatch.setattr(ff, "due", lambda root, name: True)
    monkeypatch.setattr(ff, "fetch", lambda c, codex, **kw: seen.update(kw) or ff.Result())
    gone = worker._gone_event("louvre")
    stop = worker._AnyStop(worker._stop, gone)        # as `_acquire_worker` builds it
    worker._figure_pass(_Con(), _col(), stop, started=0.0)
    assert not seen["stop"].is_set()
    gone.set()
    try:
        assert seen["stop"].is_set()
    finally:
        gone.clear()


def test_the_slice_stays_marked_until_the_acquisition_thread_returns(monkeypatch, logged):
    """Architecture's N1 on 4c: after the slice returned, its report's log
    write may wait out the busy timeout; an `_acquire` then still pre-empts
    and re-arms, and the mark goes in `_acquire_worker`'s `finally` only."""
    col = SimpleNamespace(**vars(_col()), acquire_enabled=True, profile="full")
    marked_after_slice = []

    def figure_pass(con, c, stop, started):
        with worker._acquire_lock:
            worker._in_figure_slice.add(c.name)          # as `_figure_pass` marks it
    monkeypatch.setattr(worker, "_figure_pass", figure_pass)

    class Con:
        def close(self):
            marked_after_slice.append("louvre" in worker._in_figure_slice)
    monkeypatch.setattr(worker.db, "connect", lambda c: Con())
    monkeypatch.setattr(worker.acquire_engine, "run_acquisition", lambda *a, **k: {})
    monkeypatch.setattr(worker, "_background_priority", lambda: None)
    try:
        worker._acquire_worker(col, None, "full", "test")
        assert marked_after_slice == [True], "still marked while the thread ends"
        assert "louvre" not in worker._in_figure_slice, "taken off as the thread returns"
    finally:
        worker._in_figure_slice.discard("louvre")
        worker._acquire_done.pop("louvre", None)
