"""tests/test_oom_hold.py — AN OOM KILL IS NOT RELAUNCHED UNTIL ITS CAUSE IS
KNOWN (operator, 2026-11-19, "A"; app/engines/oom_hold.py, app/node/worker_guard.py): the
first memory kill in the worker's cgroup writes a hold naming what it was
doing; while it is in force no worker starts; a release names the cause or
the diagnostic and is kept. Every other end of the worker is as before."""
import json
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from app.engines import oom_hold
from app.node import worker_guard


def _cgroup(tmp_path, kills: int = 0) -> Path:
    cg = tmp_path / "cgroup"
    cg.mkdir(exist_ok=True)
    (cg / "memory.events").write_text(f"low 0\nhigh 0\nmax 12\noom 3\noom_kill {kills}\n")
    (cg / "memory.peak").write_text(str(23 * 2 ** 30))
    return cg


def _log() -> list[dict]:
    p = oom_hold.path().parent / oom_hold.LOG_FILE
    return [json.loads(line) for line in p.read_text().splitlines()]


def test_the_first_hold_is_kept_and_a_release_names_the_cause_or_the_diagnostic():
    assert oom_hold.held() is None
    first = oom_hold.hold("worker", {"last_lines": ["eurlex5: 32021R2017 el"]}, now=0)
    again = oom_hold.hold("cgroup", {"in_flight": []}, now=60)
    assert again == first and oom_hold.held()["kind"] == "worker", "the first kill's cause is the one owed"
    for bad in ({}, {"cause": "x", "diagnostic": "y"}, {"cause": ""}):
        with pytest.raises(ValueError, match="in words"):
            oom_hold.release(**bad)
    assert oom_hold.held() is not None, "a refused release lifts nothing"
    out = oom_hold.release(cause="32021R2017 el: 5.25 GB to chunk", now=120)
    assert oom_hold.held() is None and out["released"] == first
    held, released = _log()
    assert held == {"held": first} and released["cause"].startswith("32021R2017") and "diagnostic" not in released
    with pytest.raises(ValueError, match="no OOM hold"):
        oom_hold.release(diagnostic="the peak per byte is logged")


def test_the_hold_is_said_in_plain_words_with_its_release():
    says = oom_hold.describe(oom_hold.hold("cgroup", {"memory_peak": 23 * 2 ** 30}, now=0))
    assert says.startswith("HELD since 1970-01-01T00:00:00Z") and "parse-pool child" in says
    assert "23.0 GB" in says and "louise node release-oom --cause" in says and str(oom_hold.path()) in says


def test_a_kill_is_one_past_the_process_baseline_and_its_handler_runs_once(tmp_path, monkeypatch):
    cg = _cgroup(tmp_path, kills=2)
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    seen: list[tuple[int, int]] = []
    oom_hold.on_kill(lambda b, a: seen.append((b, a)))
    assert oom_hold.baseline() == 2 and oom_hold.killed() is None, "kills before this process are not its own"
    _cgroup(tmp_path, kills=3)
    assert oom_hold.killed() == (2, 3) and oom_hold.killed() == (2, 3) and seen == [(2, 3)]


def test_where_the_counter_does_not_read_nothing_is_a_kill(tmp_path):
    assert oom_hold.oom_kills() is None and oom_hold.killed() is None
    stop = threading.Event()
    oom_hold.watch(stop, lambda b, a: pytest.fail("no counter, no kill"), every_s=0.01)


def test_the_watcher_calls_the_handler_on_the_first_kill_and_ends(tmp_path, monkeypatch):
    cg = _cgroup(tmp_path)
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    seen: list[tuple[int, int]] = []
    stop = threading.Event()
    t = threading.Thread(target=oom_hold.watch, args=(stop, lambda b, a: seen.append((b, a))),
                         kwargs={"every_s": 0.01})
    t.start()
    time.sleep(0.05)
    assert seen == [] and t.is_alive()
    _cgroup(tmp_path, kills=1)
    t.join(timeout=5)
    assert not t.is_alive() and seen == [(0, 1)]


# --- the guard: the worker's container command --------------------------------

FAKE_WORKER = r'''
import os, signal, sys
from pathlib import Path
runs, events, plan = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3].split(",")
n = int(runs.read_text()) if runs.exists() else 0
runs.write_text(str(n + 1))
what = plan[min(n, len(plan) - 1)]
print(f"run {n}: parsing eurlex5 32021R2017 el", flush=True)
if what == "oom":           # the kernel's kill: the counter rises, then SIGKILL
    t = events.read_text()
    k = int(t.rsplit("oom_kill ", 1)[1])
    events.write_text(t.replace(f"oom_kill {k}", f"oom_kill {k + 1}"))
    os.kill(os.getpid(), signal.SIGKILL)
if what == "kill":          # a SIGKILL that was not the memory killer's
    os.kill(os.getpid(), signal.SIGKILL)
sys.exit(int(what))
'''


def _guard(tmp_path, monkeypatch, plan: str, *, then=None, stopping=None):
    cg = _cgroup(tmp_path)
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    runs = tmp_path / "runs"
    cmd = [sys.executable, "-c", FAKE_WORKER, str(runs), str(cg / "memory.events"), plan]
    t = threading.Thread(target=then, daemon=True) if then else None
    if t:
        t.start()
    rc = worker_guard.run(command=cmd, poll_s=0.02, say_s=0.05, stopping=stopping)
    if t:
        t.join(timeout=10)
    return rc, int(runs.read_text()) if runs.exists() else 0


def _when_held(fn, timeout: float = 20.0):
    def go():
        end = time.monotonic() + timeout
        while oom_hold.held() is None and time.monotonic() < end:
            time.sleep(0.01)
        fn()
    return go


def test_a_worker_the_kernel_killed_for_memory_stays_down_until_released(tmp_path, monkeypatch, capfd):
    rel: list[dict] = []
    rc, runs = _guard(tmp_path, monkeypatch, "oom,0",
                      then=_when_held(lambda: (time.sleep(0.2), rel.append(dict(oom_hold.held())),
                                               oom_hold.release(cause="32021R2017 el"))))
    assert rc == 0 and runs == 2, "held, then started again once released"
    (rec,) = rel
    assert rec["kind"] == "worker" and rec["exit"] == "SIGKILL" and rec["oom_kill"] == [0, 1]
    assert rec["memory_peak"] == 23 * 2 ** 30 and rec["last_lines"] == ["run 0: parsing eurlex5 32021R2017 el"]
    err = capfd.readouterr().err
    assert "killed the worker for memory: not relaunched" in err and "HELD since" in err


def test_a_stop_while_held_ends_the_guard_and_starts_nothing(tmp_path, monkeypatch):
    stop = threading.Event()
    rc, runs = _guard(tmp_path, monkeypatch, "oom,0", then=_when_held(stop.set), stopping=stop)
    assert rc == 0 and runs == 1 and oom_hold.held() is not None, "the hold outlives the container"
    rc, runs = _guard(tmp_path, monkeypatch, "0", stopping=stop)
    assert rc == 0 and runs == 1, "a hold in force at start: no worker is started"


def test_a_worker_that_stopped_itself_on_a_kill_in_its_cgroup_is_held(tmp_path, monkeypatch):
    stop = threading.Event()
    rc, runs = _guard(tmp_path, monkeypatch, str(oom_hold.EXIT_HELD), then=_when_held(stop.set),
                      stopping=stop)
    assert rc == 0 and runs == 1
    rec = oom_hold.held()
    assert rec["kind"] == "cgroup" and rec["exit"] == oom_hold.EXIT_HELD, "written where the worker could not"


@pytest.mark.parametrize("plan,code", [("3", 3), ("130", 130), ("1", 1), ("kill", 128 + signal.SIGKILL)])
def test_every_other_end_is_the_worker_own_and_its_restart_policy_acts(tmp_path, monkeypatch, plan, code):
    rc, runs = _guard(tmp_path, monkeypatch, plan)
    assert (rc, runs) == (code, 1) and oom_hold.held() is None


def test_the_watcher_samples_which_process_holds_what(tmp_path, monkeypatch):
    cg = _cgroup(tmp_path)
    proc = tmp_path / "proc"
    for pid, anon, adj, cmd in ((7, 6_000_000, 0, b"python\0-m\0app.worker\0"),
                                (9, 4_700_000, 500, b"python\0-c\0from multiprocessing.spawn\0")):
        d = proc / str(pid)
        d.mkdir(parents=True)
        (d / "status").write_text(f"Name:\tpython\nRssAnon:\t{anon} kB\nRssFile:\t10 kB\n")
        (d / "oom_score_adj").write_text(f"{adj}\n")
        (d / "cmdline").write_bytes(cmd)
    (cg / "cgroup.procs").write_text("9\n7\n12\n")       # 12: gone meanwhile
    got = oom_hold.processes(str(cg), proc=str(proc))
    assert [(p["pid"], p["rss_anon"], p["oom_score_adj"]) for p in got] == [
        (7, 6_000_000 * 1024, 0), (9, 4_700_000 * 1024, 500)], "largest first"
    assert got[0]["cmd"] == "python -m app.worker"
    assert oom_hold.processes(str(tmp_path / "none")) == []
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    monkeypatch.setattr(oom_hold, "processes", lambda cgroup=None: [{"pid": 7}])
    stop = threading.Event()
    t = threading.Thread(target=oom_hold.watch, args=(stop, lambda b, a: None), kwargs={"every_s": 0.01})
    t.start()
    end = time.monotonic() + 5
    while not oom_hold.last_sample() and time.monotonic() < end:
        time.sleep(0.01)
    stop.set()
    t.join(5)
    assert oom_hold.last_sample()["processes"] == [{"pid": 7}]


def test_the_worker_watcher_writes_the_hold_with_what_was_in_flight(monkeypatch):
    from app.engines import parallel
    from app.node import worker
    from app.node import worker_shared
    monkeypatch.setattr(worker, "_oom_held", threading.Event())
    monkeypatch.setattr(worker_shared, "_stop", threading.Event())
    stopped: list[int] = []
    monkeypatch.setattr(worker, "_handle_sigterm", lambda signum, frame: stopped.append(signum))

    class C:
        name = "eurlex5"
    parallel._enter(1, "chunks", C(), [{"uid": "32021R2017-el", "size": 180_000_000}])
    try:
        worker._on_oom_kill(4, 5)
    finally:
        parallel._leave(1)
    rec = oom_hold.held()
    assert rec["kind"] == "cgroup" and rec["oom_kill"] == [4, 5]
    (part,) = rec["in_flight"]
    assert part["collection"] == "eurlex5" and part["uids"] == [["32021R2017-el", 180_000_000]] and part["bytes"] == 180_000_000
    assert rec["reserved"] == 0 and "processes_before" in rec and "processes_now" in rec, "which process held what"
    assert stopped == [signal.SIGTERM] and worker.exit_code() == oom_hold.EXIT_HELD


def test_release_oom_and_node_show(isolated_config, capsys):
    from app.surfaces import louise
    from app.node import node_show
    assert louise.main(["node", "release-oom", "--cause", "x"]) == 2, "no hold in force"
    with pytest.raises(SystemExit):
        louise.main(["node", "release-oom", "--cause", "x", "--diagnostic", "y"])
    oom_hold.hold("worker", {"memory_peak": 2 ** 30})
    shown = node_show.show()["oom_hold"]
    assert shown["says"].startswith("HELD since") and shown["record"]["kind"] == "worker"
    capsys.readouterr()
    assert louise.main(["node", "release-oom", "--diagnostic", "the peak per byte is now logged"]) == 0
    assert oom_hold.held() is None and "oom_hold" not in node_show.show()
    assert "the peak per byte is now logged" in capsys.readouterr().out


def test_a_pass_whose_child_was_killed_for_memory_exits_137(monkeypatch, capsys):
    from app.surfaces import louise
    from app.engines import parallel
    monkeypatch.setattr(louise, "_run_releasing", lambda a: (_ for _ in ()).throw(
        parallel.MemoryKilled(0, 1, "record of eurlex5")))
    assert louise.main(["node", "show"]) == 137
    assert "killed a parse-pool child for memory" in capsys.readouterr().err


def test_a_batch_held_for_memory_is_never_said_to_be_computed_in_process(capsys):
    """München, 2026-11-20 21:44Z: "computing this batch in-process" was
    printed for a batch `compute` then held, the main process at 4.37 GB."""
    from app.engines import parallel
    parallel._note_failure(RuntimeError("x"), None, killed=True)
    err = capsys.readouterr().err
    assert "NOT computed again" in err and "computing this batch in-process" not in err
    parallel.reset_failures()


# ---- WHICH process was killed, and what it held (the lessons of EUR-Lex5, row A5) ----
#
# A kill's words fell on every row of the batch in flight, and the two units
# that carried them were bystanders of 256 MiB each (measured). The hold
# names the process killed and its part; each row says what it was to it.

def _part(uid, size, *, pid=None, exitcode=None, large=False, collection="eurlex5", peak=0):
    part = {"collection": collection, "kind": "fts", "rows": 1, "bytes": size, "estimated_peak": peak,
            "uids": [[uid, size]], "large": large, "pid": pid}
    if large:
        part["exitcode"] = exitcode
    return part


def test_a_large_part_whose_own_process_was_killed_is_named_for_certain():
    v = oom_hold.victim({"in_flight": [_part("small-a", 256 * 2 ** 20),
                                       _part("32024R0351-el", 300 * 2 ** 20, pid=4242, exitcode=-9, large=True,
                                             peak=7 * 2 ** 30),
                                       _part("32018R0688-de", 120 * 2 ** 20, pid=4243, exitcode=None, large=True)]})
    assert v["certain"] and v["pid"] == 4242 and v["others_killed"] == 0
    assert v["part"]["uids"] == [["32024R0351-el", 300 * 2 ** 20]] and v["part"]["collection"] == "eurlex5"
    words = oom_hold.said(v)
    assert "pid 4242" in words and "32024R0351-el" in words and "300 MiB of text" in words
    assert "estimated peak 7,168 MiB" in words and "every other part in flight is a bystander" in words
    assert "most likely" not in words


def test_a_large_part_that_ended_another_way_is_not_the_one_killed():
    # -15: its batch cancelled it; 0: it finished. Neither is the kernel's kill
    for code in (-15, 0, None):
        assert oom_hold.victim({"in_flight": [_part("u", 1, pid=7, exitcode=code, large=True)]}) is None


def test_with_no_exit_code_the_largest_process_gone_since_the_last_sample_is_the_likely_one():
    before = {"at": "2026-11-25T15:00:00Z", "processes": [
        {"pid": 100, "rss_anon": 9 * 2 ** 30}, {"pid": 4242, "rss_anon": 6 * 2 ** 30},
        {"pid": 4250, "rss_anon": 300 * 2 ** 20}]}
    # the lane part's process is gone and nobody read its exit code
    v = oom_hold.victim({"in_flight": [_part("32024R0351-el", 300 * 2 ** 20, pid=4242, large=True),
                                       _part("small-a", 256 * 2 ** 20)],
                         "processes_before": before, "processes_now": [{"pid": 100}, {"pid": 4250}]})
    assert not v["certain"] and v["pid"] == 4242 and v["rss_anon"] == 6 * 2 ** 30
    assert v["part"]["uids"][0][0] == "32024R0351-el"
    words = oom_hold.said(v)
    assert "most likely pid 4242" in words and "6,144 MiB anonymous at the last sample" in words
    assert "32024R0351-el" in words
    # a child of the shared pool: the pool does not know which part a child holds
    v = oom_hold.victim({"in_flight": [_part("small-a", 256 * 2 ** 20), _part("small-b", 256 * 2 ** 20)],
                         "processes_before": before, "processes_now": [{"pid": 100}, {"pid": 4250}]})
    assert v["part"] is None and v["pid"] == 4242 and v["in_flight"] == 2
    assert "a child of the shared pool: which of the 2 part(s) in flight it held is not known" in oom_hold.said(v)


def test_nothing_sampled_and_no_exit_code_names_nobody():
    assert oom_hold.victim({"in_flight": [_part("small-a", 1)]}) is None
    assert oom_hold.victim({}) is None and oom_hold.said(None) == ""
    same = [{"pid": 100, "rss_anon": 1}]
    assert oom_hold.victim({"processes_before": {"processes": same}, "processes_now": same}) is None, \
        "every sampled process is still there"


def test_the_pool_reads_a_large_parts_exit_code_only_for_a_part_with_its_own_process():
    from app.engines import parallel

    class C:
        name = "eurlex5"
    codes = iter([None, -9])
    parallel._enter(11, "fts", C(), [{"uid": "big", "size": 9}], large=True, pid=4242, exit_of=lambda: next(codes))
    parallel._enter(12, "fts", C(), [{"uid": "small", "size": 5}])
    try:
        big, small = parallel.in_flight()
        assert big["uids"][0][0] == "big" and big["exitcode"] is None, "still running"
        assert "exitcode" not in small, "a part of the shared pool has no process of its own"
        assert parallel.in_flight()[0]["exitcode"] == -9
        json.dumps(parallel.in_flight())        # a hold is written as JSON: no reader inside the record
    finally:
        parallel._leave(11)
        parallel._leave(12)
    assert parallel._exit_of == {} and parallel.in_flight() == []


def test_the_victim_is_read_before_the_handler_runs_and_the_hold_says_it(tmp_path, monkeypatch):
    from app.engines import parallel
    from app.node import worker
    from app.node import worker_shared
    cg = _cgroup(tmp_path, kills=4)
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    monkeypatch.setattr(worker, "_oom_held", threading.Event())
    monkeypatch.setattr(worker_shared, "_stop", threading.Event())
    monkeypatch.setattr(worker, "_handle_sigterm", lambda signum, frame: None)
    oom_hold.on_kill(worker._on_oom_kill)
    assert oom_hold.killed() is None and oom_hold.victim_seen() is None

    class C:
        name = "eurlex5"
    parallel._enter(21, "fts", C(), [{"uid": "32024R0351-el", "size": 300 * 2 ** 20}], large=True, pid=4242,
                    peak=7 * 2 ** 30, exit_of=lambda: -9)
    parallel._enter(22, "fts", C(), [{"uid": "small-a", "size": 256 * 2 ** 20}])
    try:
        (cg / "memory.events").write_text("oom 4\noom_kill 5\n")
        assert oom_hold.killed() == (4, 5)
    finally:
        parallel._leave(21)
        parallel._leave(22)
    rec = oom_hold.held()
    assert rec["killed"]["certain"] and rec["killed"]["pid"] == 4242
    assert rec["killed"]["part"]["uids"] == [["32024R0351-el", 300 * 2 ** 20]]
    said = oom_hold.describe(rec)
    assert "the process killed is pid 4242" in said and "32024R0351-el" in said and "release-oom" in said

    e = parallel.MemoryKilled(4, 5, "fts of eurlex5")
    assert "pid 4242" in str(e) and "not computed again until the cause is known" in str(e)
    assert e.role_of("32024R0351-el") == "THIS document is in the part whose process was killed"
    assert e.role_of("small-a").startswith("this document is a bystander")


def test_a_kill_nobody_could_read_says_so_on_every_row():
    from app.engines import parallel
    e = parallel.MemoryKilled(4, 5, "fts of eurlex5")
    assert e.victim is None and "the process killed" not in str(e)
    assert e.role_of("any") == "which document the killed process held is not known"


def test_each_sample_says_what_the_kernel_counts_and_what_the_pool_reserved(tmp_path, monkeypatch):
    """The third hold (2026-12-03): the memory watcher, reading `anon`, said
    nothing in the 15 minutes before the kill. Each 5 s sample now keeps the
    cgroup's memory.current and memory.stat (dirty and writeback pages, the
    kernel's own) and the parse pool's reservations and parts in flight, so
    the next hold says which filled the cap."""
    from app.engines import parallel
    cg = _cgroup(tmp_path)
    (cg / "memory.current").write_text(f"{24 * 2 ** 30}\n")
    (cg / "memory.stat").write_text("anon 21000\nfile 3000\nfile_dirty 700\nfile_writeback 50\n"
                                    "kernel 400\nshmem 0\npgfault 99\n")
    got = oom_hold.memory_stat(str(cg))
    assert got == {"current": 24 * 2 ** 30, "anon": 21000, "file": 3000, "file_dirty": 700,
                   "file_writeback": 50, "kernel": 400, "shmem": 0}, "only the counted lines"
    assert oom_hold.memory_stat(str(tmp_path / "none")) == {}
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    monkeypatch.setattr(oom_hold, "processes", lambda cgroup=None: [])
    monkeypatch.setattr(parallel, "reserved", lambda: 5 * 2 ** 30)
    held = [{"who": "a fts part of eurlex5 (2 rows)", "bytes": 5 * 2 ** 30, "held_s": 61.0, "resident": False}]
    monkeypatch.setattr(parallel, "reservations", lambda: held)
    monkeypatch.setattr(parallel, "in_flight", lambda: [
        {"collection": "pubmed", "kind": "prepare"}, {"collection": "eurlex5", "kind": "fts"},
        {"collection": "eurlex5", "kind": "fts"}])
    oom_hold._sample.clear()
    stop = threading.Event()
    t = threading.Thread(target=oom_hold.watch, args=(stop, lambda b, a: None), kwargs={"every_s": 0.01})
    t.start()
    end = time.monotonic() + 5
    while not oom_hold.last_sample() and time.monotonic() < end:
        time.sleep(0.01)
    stop.set()
    t.join(5)
    sample = oom_hold.last_sample()
    assert sample["memory"]["file_dirty"] == 700 and sample["memory"]["current"] == 24 * 2 ** 30
    assert sample["pool"] == {"reserved": 5 * 2 ** 30, "in_flight": 3,
                              "in_flight_by": {"pubmed:prepare": 1, "eurlex5:fts": 2},
                              "reservations": held}, "who holds the reservations (2026-12-08)"


def test_the_watcher_writes_the_cgroup_s_climb_down_and_every_hold_carries_it(tmp_path, monkeypatch, capfd):
    """Operator, 2026-12-09, "Make it part of RAGE": the watcher's sample lived
    in the worker alone, and a kill of its main process took it. Each sample
    now also goes, compact, into state/memory-cgroup.json — a ring of the
    last SERIES_KEPT — which the guard's hold carries, and `describe` names
    the highest against the cap, who held it and what was in flight."""
    from collections import deque

    from app.engines import parallel
    cg = _cgroup(tmp_path)
    (cg / "memory.max").write_text(f"{16 * 2 ** 30}\n")
    (cg / "memory.current").write_text(f"{10 * 2 ** 30}\n")
    (cg / "memory.stat").write_text(f"anon {13 * 2 ** 30}\nfile {2 ** 30}\nfile_dirty 0\nkernel 0\n")
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    monkeypatch.setattr(oom_hold, "_series", deque(maxlen=4))
    monkeypatch.setattr(oom_hold, "processes", lambda cgroup=None: [
        {"pid": 9, "comm": "louise-parse", "rss_anon": 3 * 2 ** 30}, {"pid": 7, "comm": "python", "rss_anon": 2 ** 30}])
    monkeypatch.setattr(parallel, "in_flight", lambda: [{"collection": "wikidata", "kind": "pack"}])
    currents = iter([10, 15, 12, 11, 11, 11, 11, 11, 11, 11, 11, 11] + [11] * 500)
    real_stat = oom_hold.memory_stat
    monkeypatch.setattr(oom_hold, "memory_stat", lambda cgroup=None: {**real_stat(cgroup),
                                                                     "current": next(currents) * 2 ** 30})
    stop = threading.Event()
    t = threading.Thread(target=oom_hold.watch, args=(stop, lambda b, a: None), kwargs={"every_s": 0.01})
    t.start()
    end = time.monotonic() + 5
    while len(oom_hold.series_now()) < 4 and time.monotonic() < end:
        time.sleep(0.01)
    stop.set()
    t.join(5)
    written = oom_hold.series_read()
    assert len(written) == 4, "the last SERIES_KEPT, no more"
    assert written[-1]["max"] == 16 * 2 ** 30 and written[-1]["anon"] == 13 * 2 ** 30
    assert written[-1]["top"] == [["louise-parse", 9, 3 * 2 ** 30], ["python", 7, 2 ** 30]]
    assert written[-1]["in_flight_by"] == {"wikidata:pack": 1}
    # the guard's hold, the worker's main process killed: the series from the file
    oom_hold._reset()
    rc, runs = _guard(tmp_path, monkeypatch, "oom,0",
                      then=_when_held(lambda: (time.sleep(0.2), oom_hold.release(cause="the pack pass"))))
    assert rc == 0 and runs == 2
    entry = json.loads((oom_hold.state_dir() / oom_hold.LOG_FILE).read_text().splitlines()[0])
    assert entry["held"]["cgroup_series"] == written, "the hold carries the cgroup's climb"
    said = oom_hold.series_said([written[0], {**written[1], "current": 16 * 2 ** 30 - 2 ** 27, "at": "T-peak"},
                                 *written[2:]])
    assert said.startswith("the cgroup's highest sample 15.88 GiB of 16.00 GiB at T-peak (anon 13.00 GiB"), said
    assert f", its last {written[-1]['current'] / 2 ** 30:.2f} GiB of 16.00 GiB at {written[-1]['at']}" in said
    assert "largest louise-parse 9 3.00 GiB, python 7 1.00 GiB; in flight wikidata:pack 1" in said
    assert "The cgroup's highest sample" in oom_hold.describe({"kind": "worker", "at": "now",
                                                               "cgroup_series": written})
    assert oom_hold.series_said([]) == "" and oom_hold.series_read(tmp_path / "nowhere") == []


def test_a_part_writer_killed_for_memory_ends_the_pass_with_137_whatever_raised(tmp_path, monkeypatch, capsys):
    """München, 2026-12-09, 18:20:32Z: the kernel killed the wikidata retry's
    part writer (louise-write, 2.41 GB anon); the build read the broken pool
    as a crash, exited 1, and its supervisor ran it again. A writer's kill is
    MemoryKilled, as a parse child's is; and any broken pool that reaches
    `main` after the cgroup's oom_kill rose is 137, held — never exit 1."""
    from concurrent.futures import Future
    from concurrent.futures.process import BrokenProcessPool

    from app.surfaces import louise
    from app.engines import parallel
    from app.pack import build
    cg = _cgroup(tmp_path, kills=0)
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    assert oom_hold.baseline() == 0
    broken: Future = Future()
    broken.set_exception(BrokenProcessPool("A process in the process pool was terminated abruptly"))
    with pytest.raises(BrokenProcessPool):
        build.writer_answer(broken, "family=event/range=13 part 12")      # no kill: the crash it is
    _cgroup(tmp_path, kills=1)
    with pytest.raises(parallel.MemoryKilled, match=r"killed a part writer for memory \(family=event/range=13 "
                                                     r"part 12; the cgroup's oom_kill 0 -> 1"):
        build.writer_answer(broken, "family=event/range=13 part 12")

    def broke(_a):
        raise RuntimeError("the build stopped") from BrokenProcessPool("terminated abruptly")
    monkeypatch.setattr(louise, "_run_releasing", broke)
    assert louise.main(["node", "show"]) == 137
    err = capsys.readouterr().err
    assert "killed a process of this command for memory (the cgroup's oom_kill 0 -> 1)" in err and "exit 137" in err


def test_a_broken_pool_without_a_kill_is_still_a_crash(tmp_path, monkeypatch):
    from concurrent.futures.process import BrokenProcessPool

    from app.surfaces import louise
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(_cgroup(tmp_path, kills=4)))
    monkeypatch.setattr(louise, "_run_releasing", lambda a: (_ for _ in ()).throw(BrokenProcessPool("x")))
    with pytest.raises(BrokenProcessPool):
        louise.main(["node", "show"])


# ---- A KILL ITS OWNER HOLDS ITSELF (2026-12-18: wikipedia-nemo's scheduled check,
# killed at 18.8 GiB, and the worker's watcher stopped every stage for 14 min) ----

def _sampled(*procs: dict) -> None:
    oom_hold._sample.clear()
    oom_hold._sample.update({"at": "2026-12-18T03:15:30Z", "processes": list(procs)})


CHECK = {"pid": 279, "sid": 279, "ppid": 1, "rss_anon": 18_996 * 2 ** 20, "comm": "python", "oom_score_adj": 500}
CHECK_CHILD = {"pid": 280, "sid": 279, "ppid": 279, "rss_anon": 400 * 2 ** 20, "comm": "louise-parse"}
WORKER_CHILD = {"pid": 300, "sid": 1, "ppid": 7, "rss_anon": 2 * 2 ** 30, "comm": "louise-parse"}


def test_a_kill_its_owner_holds_leaves_the_worker_running_and_the_next_kill_is_read(tmp_path, monkeypatch, capsys):
    cg = _cgroup(tmp_path, kills=2)
    monkeypatch.setattr(oom_hold, "CGROUP_DIR", str(cg))
    seen: list[tuple[int, int]] = []
    oom_hold.on_kill(lambda b, a: seen.append((b, a)))
    assert oom_hold.baseline() == 2
    oom_hold.own(279, "wikipedia-nemo's scheduled check", exit_of=lambda: -9)
    _sampled(CHECK, CHECK_CHILD, WORKER_CHILD)
    monkeypatch.setattr(oom_hold, "processes", lambda cgroup=None: [WORKER_CHILD])
    _cgroup(tmp_path, kills=3)
    assert oom_hold.killed() is None and seen == [], "the check's kill is not the worker's"
    assert oom_hold.held() is None and oom_hold.baseline() == 3, "no hold; the baseline moves past it"
    owned = oom_hold.owned_kills()
    assert len(owned) == 1 and owned[0]["owner"] == "wikipedia-nemo's scheduled check"
    assert owned[0]["killed"]["pid"] == 279 and owned[0]["oom_kill"] == [2, 3]
    assert _log()[-1]["owned_kill"]["owner"] == "wikipedia-nemo's scheduled check", "kept in the hold log"
    err = capsys.readouterr().err
    assert "[oom] the kernel killed wikipedia-nemo's scheduled check for memory" in err
    assert "pid 279" in err and "the worker goes on" in err
    # the NEXT kill, of the worker's own child, is the worker's as before
    _sampled(WORKER_CHILD)
    monkeypatch.setattr(oom_hold, "processes", lambda cgroup=None: [])
    _cgroup(tmp_path, kills=4)
    assert oom_hold.killed() == (3, 4) and seen == [(3, 4)]
    assert oom_hold.victim_seen()["pid"] == 300


def test_whose_kill_is_read_from_the_session_and_the_parent_and_doubt_is_the_workers():
    oom_hold.own(279, "wikipedia-nemo's scheduled check", exit_of=lambda: None)
    oom_hold.own(900, "wikidata's update pass", exit_of=lambda: -9)

    def v(p: dict, **kw) -> dict:
        return oom_hold.victim({"processes_before": {"processes": [p]}, "processes_now": [], **kw})
    assert oom_hold.owner_of(v(CHECK), [CHECK], 1) == "wikipedia-nemo's scheduled check", "its own process"
    assert oom_hold.owner_of(v(CHECK_CHILD), [CHECK_CHILD], 1) == "wikipedia-nemo's scheduled check", \
        "a child of its pool, in its session"
    pass_child = {"pid": 901, "sid": 1, "ppid": 900, "rss_anon": 2 ** 30}
    assert oom_hold.owner_of(v(pass_child), [pass_child], 1) == "wikidata's update pass", "a child of the pass"
    assert oom_hold.owner_of(v(WORKER_CHILD), [WORKER_CHILD], 1) is None, "the worker's own child"
    assert oom_hold.owner_of(None, [], 1) is None, "nothing read: the worker's"
    # several kills at once, and one of the processes gone is the worker's
    assert oom_hold.owner_of(v(CHECK), [CHECK, WORKER_CHILD], 2) is None
    assert oom_hold.owner_of(v(CHECK), [CHECK, CHECK_CHILD], 2) == "wikipedia-nemo's scheduled check"
    # the owner's own process ended another way
    oom_hold.own(279, "wikipedia-nemo's scheduled check", exit_of=lambda: 0)
    assert oom_hold.owner_of(v(CHECK), [CHECK], 1) is None
    # a part of the worker's own ended by SIGKILL is certain, and the worker's
    certain = oom_hold.victim({"in_flight": [{"pid": 4242, "exitcode": -9, "bytes": 1}],
                               "processes_before": {"processes": [CHECK]}, "processes_now": []})
    assert certain["certain"] and oom_hold.owner_of(certain, [CHECK], 1) is None


def test_an_owner_outlives_its_process_by_the_grace_then_is_forgotten():
    oom_hold.own(279, "x's scheduled check")
    oom_hold.disown(279, now=1000.0)
    assert oom_hold.owner_of({"pid": 279}, [], 1) == "x's scheduled check", "the watcher reads 5 s late"
    oom_hold.disown(1, now=1000.0 + oom_hold.OWNED_GRACE_S + 1)
    assert oom_hold.owner_of({"pid": 279}, [], 1) is None


def test_a_sample_says_each_process_s_session_and_parent(tmp_path):
    import os
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "cgroup.procs").write_text(f"{os.getpid()}\n")
    me = oom_hold.processes(str(cg))
    assert me[0]["pid"] == os.getpid() and me[0]["sid"] == os.getsid(0) and me[0]["ppid"] == os.getppid()
