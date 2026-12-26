"""ONE DECODE PER UNIT AT A TIME (2026-12-07, the worker OOM-killed at
00:26:42Z): wikidata's embed stream ran 65 threads; 37 of them missed the
same records frame at once and each decoded it, ~173 MB apiece, 6.4 GB in
Arrow's pool, 20.5 GB anon at the kill. The read cache loads a unit once
whoever asks meanwhile (single flight), a records frame is decoded straight
into one `bytes` (never through Arrow's pool), and the frames decoded at
once are bounded in bytes (the decode gate)."""
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.engines import backend
from app.engines.backend import DecodeGate, GroupCache
from app.pack import records

ROOT = Path(__file__).resolve().parent.parent

THREADS = 40


def _together(fn, n=THREADS):
    """`fn(i)` on n threads started together; their results in order."""
    out: list = [None] * n
    errors: list = []
    start = threading.Barrier(n)

    def run(i):
        start.wait()
        try:
            out[i] = fn(i)
        except BaseException as e:   # noqa: BLE001 — kept for the assertion
            errors.append(e)
    ts = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    return out, errors


# --- the cache: one load per key ----------------------------------------------------

def test_threads_missing_one_unit_together_load_it_once():
    c = GroupCache(1 << 20)
    r = c.reader("frames")
    loads = []

    def load():
        loads.append(1)
        time.sleep(0.2)                      # every other thread arrives meanwhile
        return ["line"], 4
    got, errors = _together(lambda i: r.get_or_load(("part", 0), load))
    assert not errors and len(loads) == 1
    assert all(g is got[0] for g in got), "every caller is handed the one value"
    s = c.stats()["readers"]["frames"]
    assert s["joined"] == THREADS - 1 and s["misses"] == THREADS and s["units"] == 1
    assert r.get_or_load(("part", 0), load) is got[0] and len(loads) == 1, "then a hit"


def test_different_units_load_side_by_side():
    c = GroupCache(1 << 20)
    r = c.reader("frames")
    got, errors = _together(lambda i: r.get_or_load(i % 4, lambda i=i: (i % 4, 1)), n=8)
    assert not errors and got == [i % 4 for i in range(8)]
    assert len(r) == 4


def test_a_failed_load_is_raised_to_its_waiters_and_the_next_caller_loads_again():
    c = GroupCache(1 << 20)
    r = c.reader("frames")
    calls = []

    def broken():
        calls.append(1)
        time.sleep(0.2)
        raise OSError("the part went away")
    _, errors = _together(lambda i: r.get_or_load("k", broken), n=6)
    assert len(errors) == 6 and all(isinstance(e, OSError) for e in errors) and len(calls) == 1
    assert r.get_or_load("k", lambda: ("v", 1)) == "v", "nothing of the failure is kept"


def test_a_unit_that_no_longer_stands_is_loaded_again():
    c = GroupCache(1 << 20)
    r = c.reader("archive")
    r.get_or_load("g", lambda: ((1, "old"), 1))
    assert r.get_or_load("g", lambda: ((2, "new"), 1), valid=lambda v: v[0] == 2) == (2, "new")
    assert r.get_or_load("g", lambda: ((3, "x"), 1), valid=lambda v: v[0] == 2) == (2, "new")


def test_a_wait_is_bounded_then_the_caller_loads_itself(monkeypatch):
    monkeypatch.setattr(backend, "LOAD_WAIT_S", 0.1)
    c = GroupCache(1 << 20)
    r = c.reader("frames")
    release = threading.Event()
    def slow():
        release.wait(5)
        return "slow", 1
    leader = threading.Thread(target=lambda: r.get_or_load("k", slow))
    leader.start()
    deadline = time.monotonic() + 5
    while not len(c._flights) and time.monotonic() < deadline:
        time.sleep(0.01)
    t0 = time.monotonic()
    assert r.get_or_load("k", lambda: ("own", 1)) == "own"
    assert time.monotonic() - t0 < 2
    release.set()
    leader.join(5)


def test_the_stats_line_says_how_many_misses_joined_a_load():
    from app.node import worker_publish
    c = GroupCache(1 << 20)
    r = c.reader("records frames")
    def load():
        time.sleep(0.2)
        return "x", 1
    _together(lambda i: r.get_or_load("f", load), n=5)
    line = worker_publish.read_cache_line(c.stats())
    assert "records frames: 0.0 MiB in 1 units, 0 hits / 5 misses since start (4 of them joined a load in flight)" \
        in line


# --- the decode gate ----------------------------------------------------------------

def test_the_gate_admits_one_decode_larger_than_the_budget_alone():
    g = DecodeGate(100, wait_s=5)
    g.acquire(500)
    took = []
    t = threading.Thread(target=lambda: took.append(g.acquire(10)))
    t.start()
    t.join(0.3)
    assert t.is_alive() and not took, "a second decode waits while the first holds more than the budget"
    g.release(500)
    t.join(5)
    assert took == [10] and g.used == 10 and g.peak == 500 and g.waits == 1 and g.overruns == 0
    g.release(10)
    assert g.used == 0


def test_the_gate_admits_decodes_within_its_budget_together():
    g = DecodeGate(100, wait_s=5)
    g.acquire(40)
    g.acquire(60)
    assert g.used == 100 and g.waits == 0


def test_a_wait_at_the_gate_is_bounded_and_counted():
    g = DecodeGate(100, wait_s=0.1)
    g.acquire(100)
    t0 = time.monotonic()
    g.acquire(50)
    assert time.monotonic() - t0 < 2 and g.overruns == 1 and g.used == 150


def test_the_process_gate_has_the_configured_budget():
    from app.store import config
    assert backend.DECODE_GATE.budget == config.READ_DECODE_BYTES


# --- the records frames: the incident's path ------------------------------------------

def _rec(i: int) -> dict:
    return {"uid": f"fake:{i}", "native_id": str(i), "lang": "en", "title": f"Doc {i}",
            "creators": [], "date": "2001", "subjects": [], "keys": [],
            "sections": [["", f"text of document {i} " * 50]], "extra": {},
            "layer": 0, "chunks": 1, "content_hash": records.content_hash(f"Doc {i}", [["", "x"]]),
            "origin_hash": "00" * 16}


@pytest.fixture
def part(tmp_path, monkeypatch):
    """A part of one frame, a cold cache, and a decoder that counts and
    dawdles: every reader arrives while the first is decoding."""
    path = tmp_path / "00000.jsonl.zst"
    records.write_shard(path, (_rec(i) for i in range(THREADS)), frame_records=1000)
    records._frames.clear()
    with records._lock:
        records._indexes.clear()
    gate = DecodeGate(1 << 30)
    monkeypatch.setattr(backend, "DECODE_GATE", gate)
    calls: list[dict] = []
    real = records._codec

    class Slow:
        def __init__(self, codec):
            self.codec = codec

        def decompress(self, comp, **kw):
            calls.append(kw)
            time.sleep(0.2)
            return self.codec.decompress(comp, **kw)
    monkeypatch.setattr(records, "_codec", lambda level=None: Slow(real(level)))
    yield SimpleNamespace(path=path, calls=calls, gate=gate)
    records._frames.clear()


def test_threads_reading_records_of_one_frame_decode_it_once(part):
    got, errors = _together(lambda i: records.read_record(part.path, f"fake:{i}"))
    assert not errors and [g["uid"] for g in got] == [f"fake:{i}" for i in range(THREADS)]
    # one decode of the part's index, one of its frame: never one per thread
    assert len(part.calls) == 2, part.calls
    assert all(kw.get("asbytes") is True for kw in part.calls), \
        "decoded straight into bytes: nothing through Arrow's pool"
    assert part.gate.used == 0 and 0 < part.gate.peak <= part.path.stat().st_size * 50


def test_a_frame_decoded_into_bytes_is_the_frame_it_always_was(tmp_path):
    path = tmp_path / "p.jsonl.zst"
    records.write_shard(path, (_rec(i) for i in range(10)), frame_records=4)
    idx = records.read_index(path)
    import pyarrow as pa
    for k, (offset, csize, rsize, n, _first) in enumerate(idx.frames):
        with open(path, "rb") as f:
            f.seek(offset)
            comp = f.read(csize)
        before = bytes(pa.Codec("zstd").decompress(comp, decompressed_size=rsize)).split(b"\n")
        assert records.read_frame(path, idx, k) == [x for x in before if x], k
    assert backend.DECODE_GATE.used == 0


# --- every reader loads through the cache's one flight ---------------------------------

#: module -> the handle(s) on the process's read cache it reads through
READERS = {
    "app/pack/records.py": "_frames",
    "app/plugins/wikidata/pack.py": "_groups",
    "app/plugins/internetculturale/oai.py": "_CACHE",
    "app/plugins/legi/pack.py": "_groups",
    "app/plugins/pubmed/pack.py": "_groups",
    "app/plugins/wikipedia/archive.py": "_groups",
    "app/plugins/wikipedia/page_props.py": "groups",
    "app/engines/keyed_origin.py": "_groups",
}


def test_no_reader_fills_the_read_cache_by_get_then_put():
    """A `get` then a `put` on a miss is the shape that decoded one frame 37
    times at once: every reader calls `get_or_load`."""
    bad = []
    for rel, handle in READERS.items():
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "get_or_load(" in text, rel
        if re.search(rf"(?<![\w.]){re.escape(handle)}\.put\(|self\.{re.escape(handle)}\.put\(", text):
            bad.append(rel)
    assert bad == []
    # and every module that takes a handle on the read cache is listed above
    takers = {str(p.relative_to(ROOT)) for p in (ROOT / "app").rglob("*.py")
              if re.search(r"\bread_cache\(", p.read_text(encoding="utf-8")) and p.name != "backend.py"}
    # possession builds its units under its own single-flight group (app/share/possession.py)
    assert takers - set(READERS) == {"app/share/possession.py"}


def test_the_claim_index_loads_a_frame_once_for_every_thread_asking():
    from app.format import single_flight
    from app.hold.claim_index import DiskClaimIndex
    from collections import OrderedDict
    ci = object.__new__(DiskClaimIndex)
    ci._lock = threading.Lock()
    ci._frames = OrderedDict()
    ci._flights = single_flight.Group()
    loads = []

    def load(part, frame):
        loads.append((part, frame))
        time.sleep(0.2)
        return [b"line"]
    ci._load_lines = load
    got, errors = _together(lambda i: ci._lines(3, 7), n=10)
    assert not errors and loads == [(3, 7)] and all(g == [b"line"] for g in got)
