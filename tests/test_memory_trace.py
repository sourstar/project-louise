"""THE MAIN PROCESS'S CLIMB, WRITTEN DOWN (app/format/memory_trace.py; 2026-12-03,
the fourth worker hold: the kernel killed the worker's MAIN process at 15.4
GiB, and nothing said what in it had climbed). Every second its memory; at
each 256 MiB of growth its busy threads and glibc's heap; read by its guard
when it is gone and kept in the hold."""
import json
import threading
import time
from types import SimpleNamespace

from app.format import memory_trace as mt
from app.engines import oom_hold
from app.node import worker_guard

MiB = 2 ** 20


def _frame(filename, name, line, back=None):
    return SimpleNamespace(f_code=SimpleNamespace(co_filename=filename, co_name=name), f_lineno=line, f_back=back)


def test_rss_anon_is_read_from_the_process_status(tmp_path):
    st = tmp_path / "status"
    st.write_text("Name:\tpython\nVmRSS:\t 900 kB\nRssAnon:\t  2048 kB\nRssFile:\t 10 kB\n")
    assert mt.rss_anon(str(st)) == 2048 * 1024
    assert mt.rss_anon(str(tmp_path / "none")) is None
    assert isinstance(mt.rss_anon(), int), "this process's own reads"


def test_a_waiting_thread_is_counted_a_busy_one_named_with_its_app_frames():
    outer = _frame("/srv/app/node/worker.py", "_embed_parallel", 2290)
    mid = _frame("/srv/app/node/worker.py", "work", 2310, outer)
    busy = _frame("/srv/app/hold/record_source.py", "title_sections_and_source", 250, mid)
    lib = _frame("/usr/lib/python3.12/json/decoder.py", "raw_decode", 353, busy)
    waits = _frame("/usr/lib/python3.12/threading.py", "wait", 359, _frame("/srv/app/node/worker.py", "loop", 10))
    got, waiting = mt.busy_threads(frames={1: lib, 2: waits}, names={1: "embed-EUR-Lex5_0", 2: "round"})
    assert waiting == 1
    assert got == [{"thread": "embed-EUR-Lex5_0", "at": "decoder.py:353 raw_decode",
                    "app": ["app/node/worker.py:2290 _embed_parallel", "app/node/worker.py:2310 work",
                            "app/hold/record_source.py:250 title_sections_and_source"]}]


def test_a_sample_is_written_each_second_and_a_step_at_each_256_mib(tmp_path, monkeypatch):
    mt._forget(tmp_path)
    monkeypatch.setattr(mt, "busy_threads", lambda: ([{"thread": "t", "at": "x", "app": []}], 7))
    assert mt.sample(tmp_path, rss=10_000 * MiB, at="13:43:55") is None
    assert mt.sample(tmp_path, rss=10_200 * MiB, at="13:43:56") is None, "under a step"
    assert not (tmp_path / mt.STEPS_FILE).exists()
    step = mt.sample(tmp_path, rss=10_300 * MiB, at="13:43:57")
    assert step and step["from"] == 10_000 * MiB and step["waiting"] == 7 and step["busy"][0]["thread"] == "t"
    assert mt.sample(tmp_path, rss=10_500 * MiB, at="13:43:58") is None, "256 MiB above the LAST step"
    assert mt.sample(tmp_path, rss=9_000 * MiB, at="13:43:59") is None
    assert mt.sample(tmp_path, rss=9_300 * MiB, at="13:44:00")["from"] == 9_000 * MiB, "from its lowest since"
    got = mt.read(tmp_path)
    assert [s[1] for s in got["trace"]["samples"]][-2:] == [9_000 * MiB, 9_300 * MiB]
    assert len(got["steps"]["steps"]) == 2 and got == mt.snapshot()
    mt._forget(tmp_path)
    assert mt.read(tmp_path) is None, "a new process starts its own trace"


def test_the_samples_are_bounded(tmp_path, monkeypatch):
    mt._forget(tmp_path)
    monkeypatch.setattr(mt, "STEP_BYTES", 10 ** 15)
    for i in range(mt.KEEP + 50):
        mt.sample(tmp_path, rss=i * MiB, at=str(i))
    assert len(mt.read(tmp_path)["trace"]["samples"]) == mt.KEEP
    mt._forget(tmp_path)


def test_the_watch_samples_this_process_and_ends_at_its_stop(tmp_path):
    stop = threading.Event()
    t = threading.Thread(target=mt.watch, args=(stop, tmp_path), kwargs={"every_s": 0.01}, daemon=True)
    t.start()
    end = time.monotonic() + 5
    while not (tmp_path / mt.TRACE_FILE).exists() and time.monotonic() < end:
        time.sleep(0.01)
    stop.set()
    t.join(5)
    assert not t.is_alive() and mt.read(tmp_path)["trace"]["samples"][-1][1] > 0
    mt._forget(tmp_path)


def test_the_heap_says_what_is_in_use_and_what_is_free_but_held():
    h = mt.heap()
    assert h is None or (h["in_use"] > 0 and h["free_held"] >= 0)


def test_a_trace_in_words():
    got = {"trace": {"samples": [["13:47:40", 11_021 * MiB], ["13:48:04", 14_718 * MiB], ["13:48:20", 14_000 * MiB]]},
           "steps": {"steps": [{"at": "13:48:04", "from": 11_021 * MiB, "rss_anon": 14_718 * MiB,
                                "heap": {"in_use": 3_000 * MiB, "free_held": 9_000 * MiB},
                                "busy": [{"thread": "embed-EUR-Lex5_0", "at": "x",
                                          "app": ["app/node/worker.py:2310 work", "app/hold/record_source.py:250 t"]}]}]}}
    words = mt.said(got)
    assert words.startswith("the main process 11,021 MiB at 13:47:40 → 14,000 MiB at 13:48:20 "
                            "(highest 14,718 MiB at 13:48:04)")
    assert ("13:48:04: 11,021 MiB → 14,718 MiB; heap 3,000 MiB in use, 9,000 MiB free but held — "
            "embed-EUR-Lex5_0 at app/hold/record_source.py:250 t") in words
    assert mt.said(None) == ""


def test_the_guard_keeps_the_killed_main_process_trace_in_the_hold(tmp_path, monkeypatch):
    """The kernel kills the main process; it writes nothing more. What it
    wrote every second is read by its guard into the hold, and said."""
    from tests.test_oom_hold import _guard, _when_held
    state = oom_hold.state_dir()
    state.mkdir(parents=True, exist_ok=True)
    mt._forget(state)
    for i, rss in enumerate((11_021, 11_100, 14_718)):
        mt.sample(state, rss=rss * MiB, at=f"13:48:{i:02d}")
    seen: list[dict] = []
    stop = threading.Event()
    _guard(tmp_path, monkeypatch, "oom,0",
                      then=_when_held(lambda: (seen.append(dict(oom_hold.held())), stop.set())), stopping=stop)
    (rec,) = seen
    assert rec["kind"] == "worker" and [s[1] for s in rec["main_trace"]["trace"]["samples"]] == \
        [11_021 * MiB, 11_100 * MiB, 14_718 * MiB]
    assert rec["main_trace"]["steps"]["steps"][-1]["rss_anon"] == 14_718 * MiB
    assert "Its memory: the main process 11,021 MiB at 13:48:00 → 14,718 MiB at 13:48:02" in oom_hold.describe(rec)
    assert json.loads(oom_hold.path().read_text())["main_trace"] == rec["main_trace"]
    mt._forget(state)
    assert worker_guard.memory_trace is mt


def test_a_step_counts_what_glibc_does_not_see(tmp_path, monkeypatch):
    """The fifth climb (2026-12-03): +4.8 GiB with glibc's heap flat — a
    wikidata part's records as small Python objects, which live in CPython's
    own arenas, outside malloc. A step counts Python's blocks, and Arrow's
    pool where pyarrow is loaded (mimalloc, also outside malloc)."""
    import json as json_mod

    import pyarrow  # noqa: F401 — loaded, as in the worker
    before = mt.allocators()
    h0 = mt.heap()
    held = [json_mod.loads(f'{{"uid": "wikidata:Q{i}", "claims": {{"P31": ["Q5"]}}}}') for i in range(200_000)]
    after = mt.allocators()
    assert after["py_blocks"] - before["py_blocks"] > 1_000_000, "Python's objects counted"
    if h0 is not None:
        assert mt.heap()["in_use"] - h0["in_use"] < 64 * MiB, "and glibc's count barely moves: why the step needs both"
    assert isinstance(after["arrow"], int) and after["arrow_pool"]
    mt._forget(tmp_path)
    monkeypatch.setattr(mt, "busy_threads", lambda: ([], 0))
    mt.sample(tmp_path, rss=1_000 * MiB, at="a")
    step = mt.sample(tmp_path, rss=1_300 * MiB, at="b")
    assert isinstance(step["py_blocks"], int) and "arrow" in step
    del held
    mt._forget(tmp_path)


def test_the_words_say_each_allocator_and_the_blocks_a_step_added():
    got = {"steps": {"steps": [
        {"at": "15:20:25", "from": 13_000 * MiB, "rss_anon": 13_640 * MiB, "py_blocks": 40_000_000,
         "heap": {"in_use": 6_110 * MiB, "free_held": 510 * MiB}, "arrow": 12 * MiB, "busy": []},
        {"at": "15:20:28", "from": 13_640 * MiB, "rss_anon": 14_300 * MiB, "py_blocks": 52_500_000,
         "heap": {"in_use": 6_150 * MiB, "free_held": 520 * MiB}, "arrow": 12 * MiB,
         "busy": [{"thread": "publisher", "at": "decoder.py:354 raw_decode",
                   "app": ["app/hold/land.py:106 <genexpr>", "app/pack/records.py:575 iter_records"]}]}]}}
    words = mt.said(got)
    assert "15:20:25: 13,000 MiB → 13,640 MiB; heap 6,110 MiB in use, 510 MiB free but held; " \
           "Python objects 40.0 M blocks; Arrow 12 MiB — no thread busy" in words
    assert "Python objects 52.5 M blocks (+12.5 M); Arrow 12 MiB — publisher at app/pack/records.py:575 iter_records" \
        in words


def test_a_steps_file_that_cannot_be_written_is_said_in_the_trace(tmp_path, monkeypatch):
    """A failed write is never dropped in silence (until 2026-12-03 it was):
    the steps are written first; a failure is kept in the trace, with the
    last steps in short, and said."""
    mt._forget(tmp_path)
    monkeypatch.setattr(mt, "busy_threads", lambda: ([{"thread": "wikidata-pack-writer_0", "at": "x", "app": []}], 3))
    real = mt._write

    def write(path, doc):
        if path.name == mt.STEPS_FILE and len(doc["steps"]) > 1:
            return f"{path.name}: OSError: [Errno 28] No space left on device"
        return real(path, doc)
    monkeypatch.setattr(mt, "_write", write)
    for i, mib in enumerate((11_000, 11_500, 12_000, 12_500)):
        mt.sample(tmp_path, rss=mib * MiB, at=f"16:22:5{i}")
    got = mt.read(tmp_path)
    assert [x["at"] for x in got["steps"]["steps"]] == ["16:22:51"], "the file kept what it could"
    assert got["trace"]["steps_failed"] == "16:22:53: memory-steps.json: OSError: [Errno 28] No space left on device"
    assert [x["at"] for x in got["trace"]["last_steps"]] == ["16:22:51", "16:22:52", "16:22:53"]
    words = mt.said(got)
    assert "its steps could not be written: 16:22:53: memory-steps.json: OSError" in words
    assert "its last steps, in short: 16:22:51 11,500 MiB, wikidata-pack-writer_0" in words
    monkeypatch.setattr(mt, "_write", real)
    mt.sample(tmp_path, rss=13_000 * MiB, at="16:22:54")
    got = mt.read(tmp_path)
    assert "steps_failed" not in got["trace"] and len(got["steps"]["steps"]) == 4, "written again: said no more"
    mt._forget(tmp_path)


def test_a_write_that_raises_anything_never_reaches_the_worker(tmp_path):
    assert mt._write(tmp_path / "x.json", {"a": object()}) is None, "an odd value is written in words"
    (tmp_path / "dir.json").mkdir()
    (tmp_path / "dir.json.tmp").mkdir()
    assert "dir.json:" in mt._write(tmp_path / "dir.json", {"a": 1})


def test_a_slow_heap_reading_is_not_taken_again_for_a_while(monkeypatch):
    """`mallinfo2` holds glibc's arena locks while it walks every free chunk
    (227 ms over 1.5 M of them, measured): a reading slower than HEAP_SLOW_S
    is not taken again for HEAP_BACKOFF_S, and the step says why."""
    mt._state.pop("heap_after", None)
    if mt.heap() is None:
        return                                          # not glibc
    monkeypatch.setattr(mt, "HEAP_SLOW_S", -1.0)
    first = mt.heap()
    assert "in_use" in first and first["took_ms"] >= 0
    second = mt.heap()
    assert "holding glibc's arena locks" in second["skipped"]
    words = mt.said({"steps": {"steps": [{"at": "t", "from": 1, "rss_anon": 2, "heap": second, "busy": []}]}})
    assert "heap not read (the last reading took" in words
    mt._state.pop("heap_after", None)


def test_a_step_says_what_the_parse_budget_reserved_and_the_words_say_it(tmp_path, monkeypatch):
    """München, 2026-12-03 18:31Z: the steps of the first pack pass after the
    sixth kill could not say what the parse budget counted while the main
    process climbed. A step carries it (`parallel.reserved`), the words too."""
    from app.engines import parallel
    mt._forget(tmp_path)
    monkeypatch.setattr(mt, "busy_threads", lambda: ([], 0))
    give = parallel.hold(300 * MiB)
    try:
        base = parallel.reserved()
        mt.sample(tmp_path, rss=1_000 * MiB, at="a")
        step = mt.sample(tmp_path, rss=1_300 * MiB, at="b")
    finally:
        give()
    assert step["reserved"] == base and base >= 300 * MiB
    words = mt.said({"steps": {"steps": [{**step, "reserved": 2_200 * MiB}]}})
    assert "the parse budget reserved 2,200 MiB" in words
    assert mt._short_step(step)["reserved"] == base, "kept in short where the steps file could not be written"
    mt._forget(tmp_path)
