"""Architecture's probes for a69741dd (the listing phase in parallel), kept
as tests: they assert what SHOULD hold."""
from __future__ import annotations

import errno
import threading
import time

import pytest

from app.acquire import cellar, cellar_listing, eurlex_dump, work_trees
from app.acquire.spec import RemoteFile, TransferAborted
from app.transfer.bucket import Priority
from app.transfer.manager import Direction, current_handle, get_manager
from tests.acquire.test_eurlex_bulk_trees import CREATED, FX, MEMBER, MTD, _statement, _zip


@pytest.fixture(autouse=True)
def _no_cooling_left():
    """The manager is the process's: a cool-down one test earns (a 503's
    Retry-After 300) must not hold the listing of the tests after it."""
    yield
    mgr = get_manager()
    with mgr._lock:
        mgr._cool.pop(cellar.LISTING_KEY, None)


URL = "https://cellar.test"


def _setup(tmp_path, monkeypatch, years):
    monkeypatch.setattr(cellar_listing, "_base", lambda: tmp_path / "listing")
    monkeypatch.setattr(work_trees, "_BULK", {})
    base, corpus = tmp_path / "datadump", tmp_path / "corpus"
    _statement(base / "datadump-it", "it")
    _zip(base / "datadump-it" / "LEG_MTD.zip", {MEMBER: (FX / MTD).read_bytes()})
    eurlex_dump._stamp(corpus, {"it": CREATED})
    # the NO-YEAR window (cellar.NO_YEAR, F2) known whole now, empty: the
    # windows these tests list are the years they name
    cellar_listing.keep(URL,
                        cellar.NO_YEAR, ("it",), 0, None, [], force=True, at=time.time())
    due = [RemoteFile(rel_path=cellar.rel_path("it", f"3{y}R0001"), mtime=None,
                      remote=cellar.encode(f"3{y}R0001", "it")) for y in years]
    return base, corpus, due


def test_listing_threads_carry_the_pass_handle_bound_to_the_phase(tmp_path, monkeypatch):
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1978))
    seen, lock = [], threading.Lock()

    def window(client, url, year, langs, code_of, charge, place=None, learned=None):
        h = current_handle()
        with lock:
            seen.append((threading.current_thread().name, h))
        return iter(())
    monkeypatch.setattr(cellar, "_window_files", window)
    stop = threading.Event()
    with get_manager().bind(Priority.INTERACTIVE, Direction.DOWN, stop=stop):
        cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
    assert len(seen) == 8
    assert all(n.startswith("cellar-listing") for n, _ in seen)
    assert all(h.priority == Priority.INTERACTIVE and h.endpoint_key == cellar.LISTING_KEY for _, h in seen)


def test_the_sparql_answer_thread_charges_under_the_pass_handle():
    stop = threading.Event()
    got = {}
    with get_manager().bind(Priority.INTERACTIVE, Direction.DOWN, stop=stop) as handle:
        cellar._answer_of(lambda: got.setdefault("h", current_handle()))
    assert got["h"] is handle


def test_a_local_fault_ends_the_phase_promptly(tmp_path, monkeypatch):
    """A local fault (ENOSPC) ends the listing phase: no window is dispatched
    after it, and the phase raises without waiting for the windows in
    flight, whose answers come 4 s after the fault.

    ASSERTED ON WHAT WAS DISPATCHED, NOT ON A CLOCK (2026-11-27: under load
    the pool's workers began their FIRST windows up to 0.13 s after the
    fault, and the phase raised 1.8-2.7 s after it began against a 1.5 s
    bound, the setup before the first window included, nothing wrong).
    Every window but the fault's holds its worker until the phase's stop
    ends it, so no worker is free before the fault: a worker that begins a
    second window was handed it after the fault."""
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1982))
    begun, lock, at = [], threading.Lock(), {}
    in_flight, faulted, answered, over = (threading.Event() for _ in range(4))

    def slow_answer():
        # the answer 4 s after the fault, unless the test is over first
        if faulted.wait(30.0) and not over.wait(4.0):
            answered.set()

    def window(client, url, year, langs, code_of, charge, place=None, learned=None):
        with lock:
            begun.append((threading.current_thread().name, year))
        if year == 1971:
            # the fault once a slow window is in flight, so the phase has one to end
            assert in_flight.wait(30.0), "no other window began"
            at["fault"] = time.monotonic()
            faulted.set()
            raise OSError(errno.ENOSPC, "No space left on device")
        in_flight.set()
        cellar._answer_of(slow_answer)
        return iter(())
    monkeypatch.setattr(cellar, "_window_files", window)
    stop = threading.Event()
    try:
        with get_manager().bind(Priority.BACKFILL, Direction.DOWN, stop=stop):
            with pytest.raises(OSError):
                cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
            waited = answered.is_set()
            took = time.monotonic() - at["fault"]
    finally:
        over.set()
        faulted.set()                              # the answer threads end now
    workers, again = set(), []
    for name, year in begun:
        if name in workers:
            again.append(year)
        workers.add(name)
    assert not again, f"window(s) {again} begun after the fault, by a worker the fault freed"
    assert not waited, f"the phase raised {took:.1f} s after the fault, once a window in flight had answered"


def test_a_stop_ends_every_listing_thread_within_a_second_and_resumes(tmp_path, monkeypatch):
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1978))
    asked, lock = [], threading.Lock()

    def sparql(client, base_, query, *, what="", charge=None, **kw):
        with lock:
            asked.append(what)
        if "1970" in what:
            if "count" in what:
                return [{"n": {"value": "1"}, "max": {"value": "2020-01-01"}}]
            return [{"celex": {"value": "31970R0001"}, "language": {"value": cellar._LANGUAGE_URI + "ITA"},
                     "last": {"value": "2020-01-01"}}]
        return cellar._answer_of(lambda: time.sleep(30.0))
    monkeypatch.setattr(cellar, "sparql", sparql)
    stop = threading.Event()
    threading.Timer(1.0, stop.set).start()
    with get_manager().bind(Priority.BACKFILL, Direction.DOWN, stop=stop):
        t0 = time.monotonic()
        with pytest.raises(TransferAborted):
            cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
        took = time.monotonic() - t0
    assert took < 3.0, f"stopped after {took:.1f} s"
    assert not [t for t in threading.enumerate() if t.name.startswith("cellar-listing")]
    cover = cellar_listing.coverage({("31970R0001", "it")}, {"it": 0.0}, "https://cellar.test")[1]
    assert [k for k in cover if k[0] != cellar.NO_YEAR] == [(1970, "it")]
    asked.clear()
    monkeypatch.setattr(cellar, "sparql",
                        lambda c, b, q, *, what="", charge=None, **kw: (asked.append(what), [{"n": {"value": "0"}}])[1])
    cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
    assert not [w for w in asked if "1970" in w], asked
    assert len([w for w in asked if "count" in w]) == 7


def test_listing_slots_follow_the_endpoint_etiquette(tmp_path, monkeypatch):
    import dataclasses
    from app.acquire import specs
    mgr = get_manager()
    plat = mgr._platform
    monkeypatch.setattr(mgr, "_platform",
                        dataclasses.replace(plat, transfer=dataclasses.replace(plat.transfer, per_endpoint=2)))
    assert mgr.endpoint_slots(specs.EURLEX_SPEC.endpoints[0], specs.EURLEX_SPEC) == 2
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1978))
    live, peak, lock = [0], [0], threading.Lock()

    def window(client, url, year, langs, code_of, charge, place=None, learned=None):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.2)
        with lock:
            live[0] -= 1
        return iter(())
    monkeypatch.setattr(cellar, "_window_files", window)
    cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
    assert peak[0] <= 2, f"{peak[0]} Cellar queries at once with per_endpoint = 2"


def test_an_episode_in_one_listing_thread_cools_the_others(tmp_path, monkeypatch):
    import httpx
    from app.acquire import backoff
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1982))
    monkeypatch.setattr(backoff, "SCALE", 1.0)
    times, lock = [], threading.Lock()

    class Resp:
        status_code = 503
        headers = {"retry-after": "300"}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self, n):
            return iter(())

    def stream(self, *a, **k):
        with lock:
            times.append(time.monotonic())
        return Resp()
    monkeypatch.setattr(httpx.Client, "stream", stream)
    stop = threading.Event()
    with get_manager().bind(Priority.BACKFILL, Direction.DOWN, stop=stop):
        cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
    assert len(times) <= cellar.LISTING_SLOTS, \
        f"{len(times)} requests within {max(times) - min(times):.2f} s of a 503 asking Retry-After 300"


def test_a_split_learned_reshapes_later_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(cellar, "LISTING_START_GROUP", 2)
    monkeypatch.setattr(cellar, "LISTING_SLOTS", 1)
    monkeypatch.setattr(cellar_listing, "_base", lambda: tmp_path / "listing")
    monkeypatch.setattr(work_trees, "_BULK", {})
    base, corpus = tmp_path / "datadump", tmp_path / "corpus"
    for lang in ("it", "fr"):
        _statement(base / f"datadump-{lang}", lang)
        _zip(base / f"datadump-{lang}" / "LEG_MTD.zip", {MEMBER: (FX / MTD).read_bytes()})
    eurlex_dump._stamp(corpus, {"it": CREATED, "fr": CREATED})
    calls = []

    def window(client, url, year, langs, code_of, charge, place=None, learned=None):
        calls.append((year, langs))
        if len(langs) > 1 and learned is not None:
            learned["group"] = 1
        return iter(())
    monkeypatch.setattr(cellar, "_window_files", window)
    due = [RemoteFile(rel_path=cellar.rel_path(lang, c), mtime=None, remote=cellar.encode(c, lang))
           for c in ("31970R0001", "31971R0002") for lang in ("it", "fr")]
    cellar.TreeUnits()._prepare_bulk(base, corpus, ["fr", "it"], due, "eu", "https://cellar.test")
    assert (1971, ("fr", "it")) not in calls, calls


# ---- architecture's second read of 8a31ed06 ------------------------------------------------

class _Resp:
    def __init__(self, status, body=b"", headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_bytes(self, n):
        return iter([self._body]) if self._body else iter(())


def _year_of(data):
    import re
    return int(re.search(r'resource_legal_year "(\d{4})"\^\^xsd:gYear', data["query"]).group(1))


def test_one_short_503_does_not_drop_the_rest_of_the_phase(tmp_path, monkeypatch):
    import json
    import httpx
    from app.acquire import backoff
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1982))
    monkeypatch.setattr(backoff, "SCALE", 1.0)
    monkeypatch.setattr(backoff, "_sleep", lambda s: time.sleep(min(s, 0.01)))
    answered, lock, first = set(), threading.Lock(), [True]

    def stream(self, method, url, data=None, **k):
        year = _year_of(data)
        with lock:
            if first[0]:
                first[0] = False
                return _Resp(503, headers={"retry-after": "1"})
            answered.add(year)
        time.sleep(0.05)
        return _Resp(200, json.dumps({"results": {"bindings": [{"n": {"value": "0"}}]}}).encode())
    monkeypatch.setattr(httpx.Client, "stream", stream)
    stop = threading.Event()
    with get_manager().bind(Priority.BACKFILL, Direction.DOWN, stop=stop):
        cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
    assert len(answered) == 12, f"{12 - len(answered)} of 12 windows left unlisted after one short 503"


def test_a_count_that_times_out_cools_no_other_window(tmp_path, monkeypatch):
    import json
    import httpx
    from app.acquire import backoff
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1982))
    monkeypatch.setattr(backoff, "SCALE", 1.0)
    monkeypatch.setattr(backoff, "_sleep", lambda s: time.sleep(min(s, 0.01)))
    answered, lock = set(), threading.Lock()

    def stream(self, method, url, data=None, **k):
        year = _year_of(data)
        if year == 1970:
            raise httpx.ReadTimeout("timed out")
        with lock:
            answered.add(year)
        return _Resp(200, json.dumps({"results": {"bindings": [{"n": {"value": "0"}}]}}).encode())
    monkeypatch.setattr(httpx.Client, "stream", stream)
    stop = threading.Event()
    with get_manager().bind(Priority.BACKFILL, Direction.DOWN, stop=stop):
        cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
    assert answered == set(range(1971, 1982)), "every other window asked"
    assert get_manager().cooled_for(cellar.LISTING_KEY) == 0


def test_a_long_wait_leaves_the_windows_left_to_the_next_pass_in_one_line(tmp_path, monkeypatch):
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1978))
    get_manager().cool_down(cellar.LISTING_KEY, cellar.LISTING_COOL_WAIT_S + 300, "test")
    monkeypatch.setattr(cellar, "_window_files", lambda *a, **k: (_ for _ in ()).throw(AssertionError("asked")))
    said = []
    monkeypatch.setattr(cellar, "_say_cellar", lambda name: said.append)
    cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
    lines = [m for m in said if "the listing is cooled" in m]
    assert len(lines) == 1 and "8 window(s) left" in lines[0]
    assert not [m for m in said if "is not listed" in m], "never one line a window"


def test_one_year_s_languages_are_listed_in_parallel(tmp_path, monkeypatch):
    monkeypatch.setattr(cellar_listing, "_base", lambda: tmp_path / "listing")
    monkeypatch.setattr(work_trees, "_BULK", {})
    base, corpus = tmp_path / "datadump", tmp_path / "corpus"
    langs = ("de", "fr", "it", "nl")
    for lang in langs:
        _statement(base / f"datadump-{lang}", lang)
        _zip(base / f"datadump-{lang}" / "LEG_MTD.zip", {MEMBER: (FX / MTD).read_bytes()})
    eurlex_dump._stamp(corpus, {lang: CREATED for lang in langs})
    due = [RemoteFile(rel_path=cellar.rel_path(lang, "31993R0001"), mtime=None,
                      remote=cellar.encode("31993R0001", lang)) for lang in langs]
    live, peak, lock = [0], [0], threading.Lock()

    def window(client, url, year, ls, code_of, charge, place=None, learned=None):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
        time.sleep(0.3)
        with lock:
            live[0] -= 1
        return iter(())
    monkeypatch.setattr(cellar, "_window_files", window)
    cellar.TreeUnits()._prepare_bulk(base, corpus, list(langs), due, "eu", "https://cellar.test")
    assert peak[0] == 4, f"{peak[0]} window(s) at once for one year's 4 languages"


def test_no_thread_outlives_the_phase(tmp_path, monkeypatch):
    base, corpus, due = _setup(tmp_path, monkeypatch, range(1970, 1978))
    monkeypatch.setattr(cellar, "_window_files", lambda *a, **k: iter(()))
    stop = threading.Event()
    before = {t.ident for t in threading.enumerate()}
    with get_manager().bind(Priority.BACKFILL, Direction.DOWN, stop=stop):
        cellar.TreeUnits()._prepare_bulk(base, corpus, ["it"], due, "eu", "https://cellar.test")
    time.sleep(0.1)
    left = [t.name for t in threading.enumerate() if t.ident not in before]
    assert not left, left
