"""A part that says nothing of its size is never admitted unchecked
(2026-12-03, the worker's OOM hold of 05:31Z; operator's choice A).

88 s after a resume, every collection's parts started at once: a plugin that
declares no PARSE_PEAK_PER_BYTE gave its parts an estimate of 0, and a part
of 0 skipped both the pool's budget and the measured room. Eleven children
at 1.0-1.06 GB, ten more at 0.44-0.58 GB, a 7.6 GB main process: the kernel
killed a child parsing wikidata chunks at the 24 GiB cap. Now such a part
reserves UNDECLARED_PART_PEAK_BYTES and passes the same admission; and each
pool's child names itself, so the hold (and the kernel's own table) says
which pool held what."""
import os
import subprocess
import sys

import pytest

from app.engines import oom_hold, parallel
from tests.test_parallel_large_lane import GB, _cgroup, _coll, _HeldPool, _rows, fake_compute  # noqa: F401

D = parallel.UNDECLARED_PART_PEAK_BYTES


def test_the_default_is_the_largest_child_measured_at_the_kill():
    assert 1.06 * GB < D <= 1.1 * GB + 1


def test_a_part_with_no_estimate_is_deferred_where_the_room_is_not(fake_compute, monkeypatch):
    """The kill's shape: the cgroup near its limit, an undeclared plugin's part."""
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: 16 * GB)
    monkeypatch.setattr(parallel, "LARGE_WAIT_S", 0.05)
    monkeypatch.setattr(parallel, "_in_process", lambda *a: pytest.fail("parsed in the main process"))
    _cgroup(monkeypatch, used=int(20 * GB))                # 20 + 1.1 > 0.85 x 24 GiB
    got = parallel.compute("chunks", _coll(k=False), _rows([10, 10]))
    assert [ok for ok, _ in got] == [False, False] and {v["type"] for _, v in got} == {"MemoryWait"}
    assert pool.reserved_at_submit == [] and parallel.reserved() == 0, "nothing started, nothing held"


def test_parts_with_no_estimate_are_admitted_within_the_measured_room(fake_compute, monkeypatch):
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: 16 * GB)
    room = 3 * D + D // 2                                  # three parts fit, a fourth does not
    _cgroup(monkeypatch, used=int(0.85 * 24 * GB) - room)
    rows = _rows([10] * 16)                                # eight parts of two rows
    got = parallel.compute("chunks", _coll(k=False), rows)
    assert got == [(True, r["uid"]) for r in rows], "every row computed, in order, none deferred"
    assert max(pool.reserved_at_submit) == 3 * D, "at most three in flight: the room, measured"
    assert all(r % D == 0 for r in pool.reserved_at_submit), "each reserved the default"
    assert parallel.reserved() == 0, "every reservation given back"


def test_with_no_limit_to_read_an_undeclared_part_waits_for_nothing(fake_compute, monkeypatch):
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    rows = _rows([10] * 6)
    assert parallel.compute("chunks", _coll(k=False), rows) == [(True, r["uid"]) for r in rows]
    assert parallel.reserved() == 0


def test_the_part_in_flight_carries_the_default_for_the_yield_and_the_hold(fake_compute, monkeypatch):
    """`memory_yield` orders collections by their parts' estimates, and a
    hold records them: an undeclared part counts as the default, not 0."""
    seen: list = []
    real_enter = parallel._enter

    def enter(key, kind, collection, part, **kw):
        seen.append(kw.get("peak"))
        return real_enter(key, kind, collection, part, **kw)
    monkeypatch.setattr(parallel, "_enter", enter)
    pool = _HeldPool()
    monkeypatch.setattr(parallel, "pool", lambda: pool)
    monkeypatch.setattr(parallel, "pool_memory", lambda: None)
    parallel.compute("chunks", _coll(k=False), _rows([10] * 4))
    assert seen and set(seen) == {D}


def test_one_light_row_is_still_computed_here(monkeypatch):
    """The in-process shortcut for one light row is unchanged: it reserves
    nothing and is not handed to the pool."""
    monkeypatch.setattr(parallel, "_compute", lambda kind, c, rows: [(True, r["uid"]) for r in rows])
    monkeypatch.setattr(parallel, "pool", lambda: object())
    monkeypatch.setattr(parallel, "_reserve", lambda *a, **k: pytest.fail("one light row reserved"))
    assert parallel.compute("chunks", _coll(k=False), _rows([10])) == [(True, "e:0")]


# --- which pool a process is ------------------------------------------------------

def test_every_pools_name_is_known_to_the_hold_and_fits_the_kernels_name():
    names = {k: v for k, v in vars(parallel).items() if k.endswith("_COMM") and isinstance(v, str)}
    assert len(names) >= 13 and len(set(names.values())) == len(names), names
    for comm in names.values():
        assert comm in oom_hold.POOL_OF_COMM and len(comm.encode()) <= 15, comm
    assert set(oom_hold.POOL_OF_COMM) == set(names.values()), "the hold knows no name nobody gives"


def test_a_child_no_pool_named_is_named_by_its_parent_watch_and_a_named_one_keeps_its_name():
    """EVERY CHILD NAMED (2026-12-03: eleven processes at 4.51 GiB read "not
    named by a pool"). In a process of its own, as a child is."""
    code = ("import sys\n"
            "from app import parallel\n"
            "def comm(): return open('/proc/self/comm').read().strip()\n"
            "parallel.watch_parent(); a = comm()\n"
            "parallel.child_start(parallel.name_process, parallel.WRITE_COMM); b = comm()\n"
            "parallel.watch_parent(); c = comm()\n"
            "print(a, b, c)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert r.stdout.split() == [parallel.CHILD_COMM, parallel.WRITE_COMM, parallel.WRITE_COMM], r.stderr


def test_every_process_pool_in_the_app_names_its_children():
    """Each executor of processes the app makes is given an initializer — the
    child names itself there (`name_process`, or `watch_parent`'s own name) —
    and each child a pool's initializer does not reach names itself first."""
    import ast
    from pathlib import Path
    root = Path(parallel.__file__).parents[1]
    bare = []
    for f in sorted(root.rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name in ("ProcessPoolExecutor", "_Executor") and not any(k.arg == "initializer" for k in node.keywords):
                bare.append(f"{f.relative_to(root.parent)}:{node.lineno}")
    assert bare == [], f"an executor of processes whose children are not named: {bare}"
    for mod, comm in (("app/hold/claim_index.py", "CLAIMS_COMM"), ("app/hold/place_index.py", "PLACES_COMM"),
                      ("app/hold/annotation_methods.py", "METHOD_COMM"),
                      ("app/hold/relocate.py", "RELOCATE_COMM"), ("app/ask/preview_child.py", "PREVIEW_COMM")):
        src = (root.parent / mod).read_text(encoding="utf-8")
        assert src.count("parallel.watch_parent()") == src.count(f"parallel.name_process(parallel.{comm})"), mod


def test_each_pools_child_names_itself():
    """In a process of its own, as a pool's child is: what the kernel reads."""
    code = ("from app import parallel\n"
            "def comm(): return open('/proc/self/comm').read().strip()\n"
            "parallel._child_init({}, None, 1); a = comm()\n"
            "parallel._child_init({}, None, 1, parallel.LANE_COMM); b = comm()\n"
            "parallel._pass_child_init(); c = comm()\n"
            "parallel.lance_child_init(); d = comm()\n"
            "print(a, b, c, d)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=False)
    assert r.stdout.split() == [parallel.PARSE_COMM, parallel.LANE_COMM, parallel.PASS_COMM,
                                parallel.LANCE_COMM], r.stderr


def test_the_lance_child_is_named():
    import inspect

    from app.store import lance_child
    src = inspect.getsource(lance_child)
    assert "initializer=parallel.lance_child_init" in src and "initializer=parallel.watch_parent" not in src


def _proc(tmp_path, procs):
    cg, proc = tmp_path / "cg", tmp_path / "proc"
    cg.mkdir()
    (cg / "cgroup.procs").write_text("\n".join(str(p) for p, _, _ in procs) + "\n")
    for pid, comm, kib in procs:
        d = proc / str(pid)
        d.mkdir(parents=True)
        (d / "status").write_text(f"Name:\t{comm}\nRssAnon:\t{kib} kB\n")
        (d / "oom_score_adj").write_text("500\n")
        (d / "cmdline").write_bytes(b"python\0-c\0spawn_main\0")
        (d / "comm").write_text(comm + "\n")
    return str(cg), str(proc)


def test_the_holds_table_names_each_processs_pool(tmp_path):
    me = os.getpid()
    cg, proc = _proc(tmp_path, [(me, "python", 7_600_000), (101, "louise-parse", 1_060_000),
                                (102, "louise-pass", 500_000), (103, "python3", 450_000)])
    got = {p["pid"]: p["pool"] for p in oom_hold.processes(cg, proc=proc)}
    assert got == {me: "the main process", 101: "the parse pool", 102: "a pass's pool",
                   103: "not named by a pool (python3)"}


def test_the_victim_is_said_with_its_pool():
    before = {"at": "05:31:20Z", "processes": [
        {"pid": 102, "rss_anon": 600 * 2 ** 20, "pool": "a pass's pool"},
        {"pid": 101, "rss_anon": 500 * 2 ** 20, "pool": "the parse pool"}]}
    v = oom_hold.victim({"in_flight": [], "processes_before": before, "processes_now": []})
    assert v["pid"] == 102 and v["pool"] == "a pass's pool"
    assert oom_hold.said(v).endswith(", a pass's pool"), oom_hold.said(v)
    before["processes"] = before["processes"][1:]
    v = oom_hold.victim({"in_flight": [], "processes_before": before, "processes_now": []})
    assert "a child of the shared pool" in oom_hold.said(v), "the parse pool's child: as before"
    del before["processes"][0]["pool"]
    v = oom_hold.victim({"in_flight": [], "processes_before": before, "processes_now": []})
    assert "a child of the shared pool" in oom_hold.said(v), "a hold written before names: as before"
