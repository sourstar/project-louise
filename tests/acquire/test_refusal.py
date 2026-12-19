"""AN ORIGIN THAT REFUSES US (München, 2026-11-30: the Met's API behind
Imperva answered 403 to 43,796 units in 40 minutes, and each was written as
an error): a status the spec declares in `refusal_statuses` defers the unit,
writes nothing, cools the endpoint so the pass starts no further unit, and
the rows such a status wrote as errors before are pending again."""
from __future__ import annotations

from dataclasses import replace

import pytest

from app.store import db
from app.acquire import engine
from app.acquire.spec import RateLimit, RemoteFile, TransportError
from tests.acquire.test_common_engine import FakeInventory, FakeUnits, _spec
from tests.acquire.test_engine_transfer import _collection, _manager


class RefusingUnits(FakeUnits):
    def __init__(self, status=403):
        super().__init__()
        self.status, self.asked = status, []

    def fetch(self, endpoint, remote, dest):
        self.asked.append(remote.rel_path)
        raise TransportError(f"https://origin.invalid/{remote.remote}: HTTPStatusError: Client error "
                             f"'{self.status} Forbidden' for url 'https://origin.invalid/x'")


def _files(n):
    return [RemoteFile(rel_path=f"a/{i}/mark.xml", remote=f"unit:{i}", mtime=1) for i in range(n)]


def _refusing_spec(units, statuses=(403, 429)):
    s = _spec(FakeInventory(_files(5)), units)
    return replace(s, etiquette=RateLimit(max_conns=1, refusal_statuses=statuses, refusal_cool_s=1800.0))


def test_a_refusal_defers_writes_nothing_and_the_pass_starts_no_further_unit(tmp_path):
    units = RefusingUnits()
    spec = _refusing_spec(units)
    manager = _manager(workers=1)
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert out.get("refused") == 1 and out["failed"] == 0
    assert len(units.asked) == 1, "the endpoint cooled down: no further unit started"
    errors = con.execute("SELECT COUNT(*) FROM fetch_files WHERE error IS NOT NULL").fetchone()[0]
    assert errors == 0, "a refusal is a deferral, never an error on a unit"
    logged = [r["message"] for r in con.execute("SELECT message FROM events")]
    assert sum("refused" in m for m in logged) == 1, "said once for the pass"
    assert manager.cooled_for(next(iter(manager._cool))) > 1000


def test_a_status_the_spec_does_not_declare_stays_the_units_error(tmp_path):
    units = RefusingUnits(status=404)
    spec = _refusing_spec(units)
    _manager(workers=1)
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    out = engine.run_acquisition(con, collection, spec, "demo")
    assert out["failed"] == 5 and "refused" not in out


def test_the_rows_a_refusal_wrote_as_errors_are_pending_again(tmp_path):
    spec = _refusing_spec(FakeUnits())
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    for i, err in enumerate(["TransportError: https://x: HTTPStatusError: Client error '403 Forbidden' for url",
                             "TransportError: met: 429 to https://x/objects",
                             "TransportError: https://x: HTTPStatusError: Client error '404 Not Found'"]):
        con.execute("INSERT INTO fetch_files(source_id,rel_path,endpoint_url,bytes_fetched,fetch_done,"
                    "profile,error,retries,updated_at) VALUES('fake',?,'u',0,0,'demo',?,1,0)",
                    (f"a/{i}/mark.xml", err))
    con.commit()
    assert engine._clear_refusals(con, spec) == 2
    rows = {r["rel_path"]: (r["error"], r["retries"]) for r in con.execute("SELECT * FROM fetch_files")}
    assert rows["a/0/mark.xml"] == (None, 0) and rows["a/1/mark.xml"] == (None, 0)
    assert "404" in rows["a/2/mark.xml"][0], "another error stays the unit's"
    plain = replace(spec, etiquette=RateLimit())
    assert engine._clear_refusals(con, plain) == 0, "a spec that declares none resets nothing"


def test_the_met_spec_is_gentle_and_declares_its_refusals():
    from app.acquire.specs import ACQUIRE_REGISTRY
    met = ACQUIRE_REGISTRY["met"]
    assert met.etiquette.refusal_statuses == (403, 429)
    # the measured pace (München, 2026-12-01: 0.5 a second ran 2,400 GETs unrefused, 4 a second
    # met a 403 every 600-900 objects), start and ceiling both
    assert met.etiquette.aimd_start_rps == 0.5 and met.etiquette.aimd_max_rps == 0.5


def test_a_pass_the_origin_refused_exits_3_deferred(capsys):
    from app.hold import records_fetch
    rc = records_fetch._report({"fetched": 1, "skipped": 4, "failed": 0, "total": 5, "refused": 1})
    assert rc == 3 and "deferred" in capsys.readouterr().err
    assert records_fetch._report({"fetched": 5, "skipped": 0, "failed": 0, "total": 5}) == 0


def test_the_refusal_backoff_doubles_from_10_s_to_5_minutes_and_resets_on_a_landed_unit():
    from app.transfer.clock import FakeClock
    from tests.transfer.test_manager import _manager as _tm
    m = _tm(clock=FakeClock())
    got = [m.refusal_backoff("met", 10.0, 300.0) for _ in range(8)]
    assert got == [10, 20, 40, 80, 160, 300, 300, 300]
    m.refusal_cleared("met")
    assert m.refusal_backoff("met", 10.0, 300.0) == 10


def test_the_met_retries_a_refusal_on_the_operators_backoff():
    from app.acquire.specs import ACQUIRE_REGISTRY
    et = ACQUIRE_REGISTRY["met"].etiquette
    assert (et.refusal_backoff_base_s, et.refusal_backoff_cap_s, et.aimd_min_rps) == (10.0, 300.0, 0.5)


def test_the_refusal_line_names_its_collection(capsys):
    from types import SimpleNamespace

    from app.transfer.clock import FakeClock
    from tests.transfer.test_manager import _manager as _tm
    m = _tm(clock=FakeClock())
    spec = SimpleNamespace(source_id="met", etiquette=RateLimit(refusal_statuses=(403,), refusal_backoff_base_s=10.0))
    f = RemoteFile(rel_path="a/1/mark.xml", remote="unit:1", mtime=1)
    engine._refused(SimpleNamespace(url="https://origin.invalid"), f, spec, m, "https://origin.invalid", 403,
                    TransportError("403"), SimpleNamespace(name="met-next"))
    assert "[met-next warn:acquire] the origin refused us (403)" in capsys.readouterr().err


# ---- a pass's LISTING the origin refused (München, 2026-12-04 22:00Z: the Met's trial ended
# on a 403; the restarted pass asked the listing 5 s later, inside the cool-down, met Imperva's
# block page, and was logged "failed" with nothing to ask it again for six hours) ----

class RefusingInventory(FakeInventory):
    def __init__(self, files, status=403):
        super().__init__(files)
        self.status = status

    def list(self, endpoint, spec, profile_filter):
        self.asked.append(profile_filter)
        raise TransportError(f"met: {self.status} to https://origin.invalid/objects: <html>ROBOTS NOINDEX</html>")


@pytest.fixture
def fake_clock_manager():
    """A manager on a fake clock, the one before it put back after the test:
    its cool-downs never reach another test."""
    from app.transfer import manager as manager_mod
    from app.transfer.clock import FakeClock
    from tests.transfer.test_manager import _manager as _tm
    before = manager_mod._manager
    clock = FakeClock()
    m = _tm(clock=clock)
    manager_mod.set_manager(m)
    yield m, clock
    manager_mod.set_manager(before)


def test_a_refused_listing_defers_the_pass_and_the_endpoint_is_not_asked_while_it_cools(
        tmp_path, fake_clock_manager):
    import threading
    inv = RefusingInventory(_files(5))
    spec = replace(_spec(inv, FakeUnits()),
                   etiquette=RateLimit(max_conns=1, refusal_statuses=(403, 429), refusal_cool_s=1800.0))
    _m, clock = fake_clock_manager
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    stop = threading.Event()
    with pytest.raises(engine.ListingDeferred) as first:
        engine.run_acquisition(con, collection, spec, "demo", stop=stop)
    assert first.value.status == 403 and first.value.retry_in == 1800.0
    clock.advance(600)
    with pytest.raises(engine.ListingDeferred) as cooling:
        engine.run_acquisition(con, collection, spec, "demo", stop=stop)
    assert len(inv.asked) == 1, "not asked while the endpoint cools down"
    assert cooling.value.status is None and cooling.value.retry_in == 1200.0
    clock.advance(1200)
    with pytest.raises(engine.ListingDeferred):
        engine.run_acquisition(con, collection, spec, "demo", stop=stop)
    assert len(inv.asked) == 2, "asked again once the cool-down ended"
    errors = con.execute("SELECT COUNT(*) FROM events WHERE level = 'error'").fetchone()[0]
    assert errors == 0


def test_a_refused_listing_follows_the_operators_backoff_as_a_unit_does(tmp_path, fake_clock_manager):
    import threading
    inv = RefusingInventory(_files(5))
    spec = replace(_spec(inv, FakeUnits()),
                   etiquette=RateLimit(max_conns=1, refusal_statuses=(403, 429),
                                       refusal_backoff_base_s=10.0, refusal_backoff_cap_s=300.0))
    _m, clock = fake_clock_manager
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    waits = []
    for _ in range(7):
        with pytest.raises(engine.ListingDeferred) as e:
            engine.run_acquisition(con, collection, spec, "demo", stop=threading.Event())
        waits.append(e.value.retry_in)
        clock.advance(e.value.retry_in)
    assert waits == [10, 20, 40, 80, 160, 300, 300]


def test_a_listing_status_the_spec_does_not_declare_raises_as_before(tmp_path, fake_clock_manager):
    import threading
    inv = RefusingInventory(_files(5), status=404)
    spec = replace(_spec(inv, FakeUnits()), etiquette=RateLimit(max_conns=1, refusal_statuses=(403, 429)))
    collection = _collection(tmp_path, plugin="fake")
    con = db.connect(collection)
    with pytest.raises(TransportError) as e:
        engine.run_acquisition(con, collection, spec, "demo", stop=threading.Event())
    assert not isinstance(e.value, engine.ListingDeferred)


def test_records_fetch_says_a_deferred_listing_and_exits_3(monkeypatch, capsys):
    from types import SimpleNamespace

    from app.hold import records_fetch

    def deferred(*a, **k):
        raise engine.ListingDeferred("the origin refused the listing (403): met: 403 to x", retry_in=20.0,
                                     status=403)
    monkeypatch.setattr(engine, "run_acquisition", deferred)
    monkeypatch.setattr(records_fetch, "route_stop_signals", lambda: None)
    rc = records_fetch.fetch(SimpleNamespace(name="met", plugin="met"), None, "full")
    assert rc == 3
    assert "deferred — the origin refused the listing (403): met: 403 to x; re-run in 20 s" \
        in capsys.readouterr().err
