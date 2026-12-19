"""THE COMPLETE LISTING, DATED AND WINDOWED (architecture, 2026-12-17).

D4: Virtuoso binds no `?modified` inside `OPTIONAL { {…} UNION {…} }` (0 of
12,709 rows dated, asked of Cellar from the architecture container; every
window the node kept from 11-26 on undated, 1,473,066 rows): the date is a
plain UNION with a NO_DATE branch, read back as no date, and every window
kept under the undated shape is listed once again.
D1: Cellar's 202 with no body is its episode, asked again, never the pass's
failure.
D2: one language a window, several at once, a window's episode its own."""
from __future__ import annotations

import gzip
import json
import threading
import time
from types import SimpleNamespace

import pytest

from app.acquire import backoff, cellar, cellar_listing, engine
from app.acquire.spec import Filter, TransferAborted, TransportError
from tests.acquire.test_cellar import (  # noqa: F401
    ACT,
    CONS,
    _spec,
    listing_cache,
    mock,
    no_wait,
)

# ---- D4: the date ----------------------------------------------------------------------------

def test_the_date_is_a_plain_union_never_inside_an_optional():
    assert "OPTIONAL" not in cellar.MODIFIED
    assert all(f"{{ ?{v} cmr:lastModificationDate ?modified }}" in cellar.MODIFIED for v in ("work", "expr", "manif"))
    assert f'BIND("{cellar.NO_DATE}"^^xsd:dateTime AS ?modified)' in cellar.MODIFIED, \
        "a unit with no date keeps its row: the count stays the count of units"
    for q in (cellar.fingerprint_query(2005, ("sv",)), cellar.page_query(2005, ("sv",), 0)):
        assert cellar.MODIFIED in q and "OPTIONAL" not in q
    forced = cellar.page_query(2005, ("sv",), 0, force=True)
    assert forced.count("OPTIONAL") == 1 and "OPTIONAL { ?work cdm:resource_legal_in-force ?inforce }" in forced, \
        "the in-force alone stays optional (it binds: 1,970 of 4,285 in 2005 sv)"


@pytest.mark.parametrize("binding, read", [
    (None, None), ({}, None), ({"value": ""}, None),
    ({"value": cellar.NO_DATE}, None), ({"value": "1000-01-01T00:00:00.000Z"}, None),
    ({"value": "2026-02-03T10:00:00Z"}, "2026-02-03T10:00:00Z"),
])
def test_no_date_and_an_unbound_date_read_as_none(binding, read):
    assert cellar._stated(binding) == read


def _kept(mock, year=2016, langs=("en",), force=False) -> dict:
    return json.loads(gzip.decompress(cellar_listing._path(mock.base, year, langs, force).read_bytes()))


def test_a_unit_with_no_date_is_listed_with_none_and_its_window_s_latest_is_the_dated_one(mock):
    mock.units[(CONS, "en")]["modified"] = cellar.NO_DATE
    spec = _spec(mock)
    got = {f.rel_path: f.mtime for f in cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=en/*",)),
                                                       years=range(2016, 2017))}
    assert got[cellar.rel_path("en", CONS)] is None
    assert got[cellar.rel_path("en", ACT)] == cellar._epoch(mock.units[(ACT, "en")]["modified"])
    assert _kept(mock)["last"] == mock.units[(ACT, "en")]["modified"]


def test_a_window_of_undated_units_keeps_no_latest(mock):
    for k in ((ACT, "en"), (CONS, "en")):
        mock.units[k]["modified"] = cellar.NO_DATE
    spec = _spec(mock)
    got = list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=en/*",)), years=range(2016, 2017)))
    assert len(got) == 2 and all(f.mtime is None for f in got)
    assert _kept(mock)["last"] is None, "the sentinel is never kept as a date"


def test_a_window_kept_under_the_undated_shape_is_listed_once_again(mock, monkeypatch):
    """Every window kept from 2026-11-26 on has `last` None: with the shape
    of its key changed, none is held, and each is paged once again."""
    real = cellar_listing.SHAPE
    assert real != "unit-modified"
    spec = _spec(mock)

    def pages() -> int:
        list(cellar.listing(spec.endpoints[0], spec, Filter(include=("lang=en/*",)), years=range(2016, 2017)))
        return sum(1 for q in mock.queries() if "OFFSET" in q)
    monkeypatch.setattr(cellar_listing, "SHAPE", "unit-modified")
    assert pages() == 1
    monkeypatch.setattr(cellar_listing, "SHAPE", real)
    assert pages() == 2, "the old shape's window is not held"
    assert pages() == 2, "the new shape's is"


# ---- D1: Cellar's 202 ----------------------------------------------------------------------

class _Resp:
    def __init__(self, status: int, body: bytes = b""):
        self.status_code, self.headers, self._body = status, {}, body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_bytes(self, n):
        yield from ([self._body] if self._body else [])


class _Client:
    def __init__(self, statuses: list[int]):
        self.statuses = statuses
        self.asked = 0

    def stream(self, method, url, **kw):
        self.asked += 1
        status = self.statuses.pop(0) if self.statuses else 202
        body = json.dumps({"results": {"bindings": [{"n": {"value": "11"}}]}}).encode() if status == 200 else b""
        return _Resp(status, body)


@pytest.fixture
def no_backoff(monkeypatch):
    monkeypatch.setattr(backoff, "SCALE", 0.0)
    monkeypatch.setattr(backoff, "_sleep", lambda s: None)


def test_a_202_is_asked_again(no_backoff):
    """München, 2026-12-17 18:52:40Z: "cellar: 202 to the 1958 page at offset
    0 (hu): b''" ended the complete listing as a failed pass."""
    client = _Client([202, 200])
    rows = cellar.sparql(client, "http://x", "SELECT 1", what="the 1958 page at offset 0 (hu)", charge=lambda n: None)
    assert rows == [{"n": {"value": "11"}}] and client.asked == 2


def test_a_202_after_the_attempts_is_the_origin_s_episode_never_a_verdict(no_backoff):
    from app.node import worker_acquire
    client = _Client([])
    with pytest.raises(TransportError) as e:
        cellar.sparql(client, "http://x", "SELECT 1", what="the 1958 page at offset 0 (hu)", charge=lambda n: None)
    assert client.asked > 1 and "202 to the 1958 page" in str(e.value)
    assert cellar._episode(e.value) and engine.transient(str(e.value)) and worker_acquire._origins_episode(e.value)


# ---- D2: windows, several at once, an episode its own ---------------------------------------

def _fake_windows(monkeypatch, *, fail=None, stop=None, hold_s=0.05):
    """`_window_files` replaced: one file per window, after `hold_s`; the
    windows in flight counted. The first window waits (up to a second) for a
    second one to start beside it: parallel or not is then seen, not timed.
    (`time.sleep` is test_cellar's no-op here: the waits are an Event's.)"""
    state = {"now": 0, "most": 0, "asked": []}
    lock = threading.Lock()
    pause = threading.Event()

    def window_files(client, base, year, languages, code_of, charge, place=None, learned=None):
        with lock:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
            state["asked"].append((year, languages))
            first = len(state["asked"]) == 1
        try:
            t0 = time.monotonic()
            while first and state["most"] < 2 and time.monotonic() - t0 < 1.0:
                pause.wait(0.005)
            pause.wait(hold_s)
            if fail is not None:
                fail(year, languages)
            if stop is not None and len(state["asked"]) >= 2:
                stop.set()
            yield cellar.RemoteFile(rel_path=f"lang={languages[0]}/{year}/3{year}R0001/tree.json", size=None,
                                    mtime=None, remote=cellar.encode(f"3{year}R0001", languages[0]))
        finally:
            with lock:
                state["now"] -= 1
    monkeypatch.setattr(cellar, "_window_files", window_files)
    return state


def _flt(*langs):
    return Filter(include=tuple(f"lang={l}/*" for l in langs))


def test_the_windows_are_asked_at_most_slots_at_once_and_come_in_the_listing_s_order(mock, monkeypatch):
    state = _fake_windows(monkeypatch)
    spec = _spec(mock)                       # max_conns=2: two slots
    got = [f.rel_path for f in cellar.listing(spec.endpoints[0], spec, _flt("en", "fr", "de"),
                                              years=range(2016, 2019))]
    want = [f"lang={l}/{y}/3{y}R0001/tree.json" for y in range(2016, 2019) for l in ("de", "en", "fr")]
    assert got == want
    assert state["most"] == 2, "in parallel, within the endpoint's slots"


def test_the_complete_listing_asks_the_works_of_no_year_too(mock, monkeypatch):
    """F2's window, listed until now by prepare alone."""
    state = _fake_windows(monkeypatch, hold_s=0)
    monkeypatch.setattr(cellar, "FIRST_YEAR", 2025)
    monkeypatch.setattr(cellar.time, "gmtime", lambda *a: time.struct_time((2026, 1, 1, 0, 0, 0, 3, 1, 0)))
    spec = _spec(mock)
    said: list[str] = []
    list(cellar.listing(spec.endpoints[0], spec, _flt("it"), say=said.append))
    assert sorted(y for y, _l in state["asked"]) == [cellar.NO_YEAR, 2025, 2026]
    assert any(m.startswith("cellar: listed the works of no year (1 language(s)") for m in said)


def test_a_window_s_episode_is_said_and_the_others_listed(mock, monkeypatch):
    def fail(year, languages):
        if (year, languages) == (2017, ("fr",)):
            raise TransportError("cellar: 500 to the 2017 page at offset 0 (fr) after 4 attempts "
                                 "(connection timed out: deferred to the next round)")
    _fake_windows(monkeypatch, fail=fail)
    spec = _spec(mock)
    said: list[str] = []
    got = {(cellar.unit_of(f)["lang"], f.rel_path.split("/")[1])
           for f in cellar.listing(spec.endpoints[0], spec, _flt("en", "fr"), years=range(2016, 2019),
                                   say=said.append)}
    assert ("fr", "2017") not in got and len(got) == 5
    assert any(m.startswith("cellar: the 2017 window (fr) is not listed (TransportError: cellar: 500 to")
               for m in said)
    assert said[-1].startswith("cellar: the complete listing: 5 of 6 window(s)")
    assert said[-1].endswith("1 not listed, asked again next pass")


def test_no_window_answering_is_the_origin_s_episode(mock, monkeypatch):
    from app.node import worker_acquire

    def fail(year, languages):
        raise backoff.Deferred(f"cellar: the {year} window ({languages[0]}) answered 3 of the 4 rows its count "
                               f"said; listed again")
    _fake_windows(monkeypatch, fail=fail)
    spec = _spec(mock)
    with pytest.raises(backoff.Deferred) as e:
        list(cellar.listing(spec.endpoints[0], spec, _flt("en", "fr"), years=range(2016, 2017)))
    assert "no window of the complete listing answered (2 asked" in str(e.value)
    assert engine.transient(str(e.value)) and worker_acquire._origins_episode(e.value)


def test_a_fault_not_the_origin_s_episode_ends_the_pass(mock, monkeypatch):
    def fail(year, languages):
        if languages == ("fr",):
            raise TransportError("cellar: 400 to the count of 2016 (fr): b'syntax'")
    state = _fake_windows(monkeypatch, fail=fail)
    spec = _spec(mock)
    with pytest.raises(TransportError, match="400 to the count") as e:
        list(cellar.listing(spec.endpoints[0], spec, _flt("en", "fr", "de"), years=range(2016, 2026)))
    assert not isinstance(e.value, backoff.Deferred)
    assert len(state["asked"]) < 30, "the windows not begun are not asked"
    assert state["now"] == 0, "nothing left running"


def test_a_stop_ends_the_listing(mock, monkeypatch):
    stop = threading.Event()
    monkeypatch.setattr(cellar, "current_handle", lambda: SimpleNamespace(stop=stop))
    state = _fake_windows(monkeypatch, stop=stop)
    spec = _spec(mock)
    with pytest.raises(TransferAborted):
        list(cellar.listing(spec.endpoints[0], spec, _flt("en", "fr", "de"), years=range(2016, 2026)))
    assert len(state["asked"]) < 30 and state["now"] == 0


def test_cellar_asking_a_long_wait_leaves_the_windows_to_the_next_pass(mock, monkeypatch):
    """A cool-down past LISTING_COOL_WAIT_S (Cellar's Retry-After, a 429) is
    not waited out window by window: the windows not begun are left at once,
    as prepare's listing leaves them."""
    from app.transfer.manager import get_manager
    state = _fake_windows(monkeypatch, hold_s=0)
    monkeypatch.setattr(get_manager(), "cooled_for", lambda key: cellar.LISTING_COOL_WAIT_S + 480)
    spec = _spec(mock)
    said: list[str] = []
    t0 = time.monotonic()
    with pytest.raises(backoff.Deferred) as e:
        list(cellar.listing(spec.endpoints[0], spec, _flt("en", "fr"), years=range(2016, 2019), say=said.append))
    assert time.monotonic() - t0 < 5 and state["asked"] == []
    assert "Cellar asked the listing to wait 600 s, more than 120 s" in str(e.value)
    assert sum(" is not listed (" in m for m in said) == 6
