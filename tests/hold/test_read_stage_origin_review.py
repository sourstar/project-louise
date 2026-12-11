"""Architecture's review probes for #1327, adopted as the PR's tests: a
landing between two reads is never lost (B1), an origin-only source's full
waiting list stops the walk and loses nothing (B2), a refused picture does not
keep the pass from being whole (B3), and a picture held under its record's
older notice is read only as fetched again (B4)."""
from __future__ import annotations

import hashlib

from app.hold import read_run, read_stage
from app.rage import origin_figures as of
from tests.hold.test_read_stage import NAME, _figs, _gate, _producer, _readings, _turn, stage  # noqa: F401
from tests.hold.test_read_stage_origin import URL, _land, _origin, _records


def _drain(p, n=12):
    """Turns until the pass says it is whole; the last turn's words."""
    r = None
    for _ in range(n):
        r = _turn(p)
        if _said(r).startswith("read met 2026-12 whole"):
            return r
    return r


def _said(r) -> str:
    return r if isinstance(r, str) else (r.idle or "")


def test_P1_a_landing_between_held_and_max_rowid_is_not_lost(stage, monkeypatch):
    _origin(stage, monkeypatch)
    f = _figs(1)
    _records(stage, ["b"])
    of.record(stage["root"], "met", URL.format("other"), _figs(1, 7)[0], "image/jpeg")   # the ledger exists
    _gate(stage)
    calls = {"n": 0}
    real = of.Reader.held

    def held(self, url):
        r = real(self, url)
        if url == URL.format("b"):
            calls["n"] += 1
            if calls["n"] == 2 and r is None:       # the prepare's lookup: it lands right after
                _land(stage, "b", f[0])
        return r
    monkeypatch.setattr(of.Reader, "held", held)
    p = _producer(stage)
    _drain(p)
    assert len(_readings(stage)) == 1, "the picture landed and was never read"


def test_P1b_a_landing_between_the_rows_and_the_max_is_not_lost(stage, monkeypatch):
    _origin(stage, monkeypatch)
    f = _figs(2)
    _records(stage, ["a", "b"])
    of.record(stage["root"], "met", URL.format("other"), _figs(1, 7)[0], "image/jpeg")
    _gate(stage)
    p = _producer(stage)
    _drain(p, 3)                                     # both wait
    real = of.Reader.landed_since
    armed = {"on": True}

    def landed_since(self, rowid):
        if rowid >= (1 << 62) or not armed["on"]:
            return real(self, rowid)
        armed["on"] = False
        rows = self._con.execute("SELECT rowid, url FROM pictures WHERE rowid > ? ORDER BY rowid",
                                 (int(rowid),)).fetchall()
        _land(stage, "a", f[0])                     # a commit between the two reads
        top = self._con.execute("SELECT coalesce(max(rowid), 0) FROM pictures").fetchone()[0]
        return int(top), [r[1] for r in rows]
    monkeypatch.setattr(of.Reader, "landed_since", landed_since)
    _drain(p)
    assert len(_readings(stage)) == 1, "a landed between the two reads and was never read"


def test_P2_past_the_bound_nothing_is_lost_when_every_picture_lands(stage, monkeypatch):
    _origin(stage, monkeypatch)
    monkeypatch.setattr(read_stage, "WAITING_KEEP", 2)
    f = _figs(5)
    names = ["a", "b", "c", "d", "e"]
    _records(stage, names)
    _gate(stage)
    p = _producer(stage)
    r = _drain(p, 4)
    assert "waits for 2 pictures not fetched yet from Musée du Louvre; the walk goes on as they land" in _said(r)
    assert read_run.progress(stage["root"], NAME)["waiting_dropped"] == 0
    for i, n in enumerate(names):
        _land(stage, n, f[i])
    r = _drain(p)
    assert len(_readings(stage)) == 5, f"{len(_readings(stage))} of 5 read; idle: {getattr(r, 'idle', r)}"
    assert _said(r) == "read met 2026-12 whole"


def test_P3_a_refused_picture_does_not_keep_the_pass_from_being_whole(stage, monkeypatch):
    _origin(stage, monkeypatch)
    f = _figs(1)
    _records(stage, ["a", "b"])
    _land(stage, "a", f[0])
    of.refuse(stage["root"], "met", URL.format("b"), "over 30,000,000 bytes")
    _gate(stage)
    p = _producer(stage)
    r = _drain(p)
    assert _said(r) == "read met 2026-12 whole", _said(r)
    assert read_run.progress(stage["root"], NAME)["refused"] == 1


def test_P3b_a_waiting_picture_the_fetch_refuses_meanwhile_is_not_waited_for(stage, monkeypatch):
    _origin(stage, monkeypatch)
    _records(stage, ["b"])
    of.record(stage["root"], "met", URL.format("other"), _figs(1, 7)[0], "image/jpeg")
    _gate(stage)
    p = _producer(stage)
    r = _drain(p, 3)
    assert "waits for 1 picture" in _said(r)
    of.refuse(stage["root"], "met", URL.format("b"), "not served (404)")
    r = _drain(p, 3)
    assert _said(r) == "read met 2026-12 whole", _said(r)


def test_P4_a_picture_held_under_the_records_old_origin_hash_is_read_as_refetched(stage, monkeypatch):
    _origin(stage, monkeypatch)
    f = _figs(2)
    _records(stage, ["a"])
    stage["src"].parts[1][0]["origin_hash"] = "h1"
    of.record(stage["root"], "met", URL.format("a"), f[0], "image/jpeg", lastmod="h0")   # stale
    _gate(stage)
    p = _producer(stage)
    _turn(p)
    of.record(stage["root"], "met", URL.format("a"), f[1], "image/jpeg", lastmod="h1")   # the fetch re-fetches
    r = _drain(p)
    from app.plugins.step import source as step_source
    want = str(step_source.native_id("louvre:a", hashlib.sha256(f[1]).hexdigest()))
    got = [x.stem for x in _readings(stage)]
    assert any(want in g for g in got), f"the current picture never read; readings {got}; last turn: {getattr(r, 'idle', r)}"
    assert len(got) == 1, "the old bytes were never read"


def test_a_restart_does_not_count_a_refused_picture_twice(stage, monkeypatch):
    """Architecture's nit 1 on cf2f269e: the walk's cursor passes a refused
    picture it skipped with nothing in flight before it, so a restart's walk
    starts after it."""
    _origin(stage, monkeypatch)
    _records(stage, ["b", "c"])
    of.refuse(stage["root"], "met", URL.format("b"), "not served (404)")
    _gate(stage)
    p = _producer(stage)
    assert p.blocked() is None
    unit = p.next()
    assert unit.url == URL.format("c")
    s = p._progress()
    assert s["refused"] == 1 and s["cursor"]["url"] == URL.format("b")


def test_a_stopped_walk_with_every_waiting_picture_in_flight_says_so(stage, monkeypatch):
    """Nit 2: not "its last N figures", the walk is not at its end."""
    _origin(stage, monkeypatch)
    p = _producer(stage)
    s = {"waiting_list": [{"uid": "louvre:a", "url": URL.format("a"), "figure": "", "container": ""}],
         "snapshot": "2026-12"}
    p._out.add(("louvre:a", URL.format("a")))
    p._source = "met"
    assert p._waiting_next(s, stopped=True) is None
    assert p._idle == "1 picture is being read; the walk goes on once it is"
