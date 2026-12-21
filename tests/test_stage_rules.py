"""THE RULES A STAGE RUNS UNDER, ONE TEST PER RULE, OVER EVERY ROW
(docs/notes/architecture-layout.md §5.6; operator, 2026-12-18: "D plus
import-linter").

A third of the record of what cost time is about WHAT RUNS WHEN, and each of
its rules was tested where an incident happened: one stage, one path. These
tests run each rule over a table — `app/stages.toml`, every thread the worker
starts and every unit of work of a collection's two threads — and over all of
app/ where the rule is about every wait and every thread. They read the files
(`tools/stages.py`, `ast`): nothing is imported, nothing runs.

  a deferral writes no error on a document     tests/test_deferral_matrix.py
  a runner with no row, a row with no runner   here
  a stop never waits for a thread              here
  a runner learns of the stop in its loop      here
  a stage that makes no progress is said       here (and tests/test_stage_progress.py)
  no wait without a bound                      here
  what keeps a verb clear of a runner          here (and the net in tests/conftest.py)
  the cores are counted in one place           here

WHAT THESE DO NOT TEST, and nothing static can: that a pass over a corpus
uses the cores the profile allows. Which functions a command can reach was
tried (an approximate call graph over the 9,656 functions of app/): 113 of
the 136 commands reach a pool by name, the ones that ran on one core among
them. It stays a measurement (`docker top`, pool_progress), as CLAUDE.md says.
"""
from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

from tools import stages

REPO = Path(__file__).resolve().parents[1]
TABLE = stages.table()
RUNNERS: list[dict] = TABLE["runner"]
UNITS: list[dict] = TABLE["unit"]

MAIN = "main loop"
#: the worker's own module, as tools/stages.py names a module: under app/
WORKER = stages.WORKER


def _worker_threads() -> dict[str, stages.Start]:
    """Started by the worker — in its own module or in one of the parts it was
    divided into (`stages.worker_modules`): a fetch's thread is started where
    acquisition is, a scan's where the scans are."""
    return {s.name: s for s in stages.starts() if s.module in stages.worker_modules() and s.kind == "thread"}


# ---- the table is the code ----------------------------------------------------

def test_every_thread_the_worker_starts_is_a_runner_and_every_runner_is_started():
    started = set(_worker_threads())
    declared = {r["name"] for r in RUNNERS} - {MAIN}
    assert started - declared == set(), "started in app/node/worker.py with no row in app/stages.toml"
    assert declared - started == set(), "a row of app/stages.toml that app/node/worker.py starts no thread for"
    assert len(RUNNERS) == len({r["name"] for r in RUNNERS}), "a runner has one row"


@pytest.mark.parametrize("runner", RUNNERS, ids=lambda r: r["name"])
def test_a_runner_runs_what_its_row_says(runner):
    stages.function(runner["runs"])             # it exists
    assert runner["life"] in ("node", "collection", "work") and runner["owns"].strip()
    if runner["name"] == MAIN:
        return
    target = _worker_threads()[runner["name"]].target
    assert target.rsplit(".", 1)[-1] == runner["runs"].rsplit(":", 1)[1].rsplit(".", 1)[-1], \
        f"the thread {runner['name']!r} is started on {target}"


def test_scheduling_md_names_every_runner_that_lives_with_the_node_or_a_collection():
    text = (REPO / "docs" / "notes" / "scheduling.md").read_text(encoding="utf-8")
    section = text[text.index("## 1. The model"):text.index("## 2. The shared resources")]
    missing = []
    for r in RUNNERS:
        if r["life"] == "work":
            continue
        module, _, qual = r["runs"].partition(":")
        short = qual.rsplit(".", 1)[-1]
        names = {f"`{short}`", f"`{module.rsplit('.', 1)[-1]}.{short}`", f"`{module}.{qual}`", f"`{qual}`"}
        if not any(n in section for n in names):
            missing.append(r["runs"])
    assert missing == [], "docs/notes/scheduling.md §1 is the prose of app/stages.toml: it names every runner"
    assert "app/stages.toml" in section


# ---- a stop never waits for a thread ------------------------------------------

def _sets_daemon(start: stages.Start) -> bool:
    """`t = threading.Timer(...)` then `t.daemon = True`, in the same function."""
    try:
        fn = stages.function(f"{start.module}:{start.within}")
    except LookupError:
        return False
    return any(isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Attribute)
               and n.targets[0].attr == "daemon" and isinstance(n.value, ast.Constant) and n.value.value is True
               for n in ast.walk(fn))


def test_every_thread_of_app_is_a_daemon():
    """A stop waits for what the worker JOINS, each with its bound, and for
    nothing else: a thread that is not a daemon holds the process at its exit
    for as long as its work takes. 97 threads; every one says `daemon=True`,
    or sets it before it starts."""
    threads = [s for s in stages.starts() if s.kind == "thread"]
    assert len(threads) > 90, "the reading found the threads"
    holding = [f"{s.module}:{s.within} l.{s.line}" for s in threads
               if s.daemon != "True" and not _sets_daemon(s)]
    assert holding == []


def test_a_process_started_by_hand_is_joined_within_a_bound_and_ended_at_a_stop():
    """`multiprocessing.Process`: not a daemon (it would be killed mid-write),
    so its parent polls its end with a bound and ends it when the worker
    stops."""
    for s in stages.starts():
        if s.kind != "process":
            continue
        fn = stages.function(f"{s.module}:{s.within}")
        joins = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == "join"]
        assert joins and all(n.args or n.keywords for n in joins), f"{s.module}:{s.within}"
        assert "terminate" in stages.calls(fn), f"{s.module}:{s.within} does not end its process at a stop"


# ---- a runner learns of the stop in its loop ----------------------------------

@pytest.mark.parametrize("runner", [r for r in RUNNERS if r["life"] != "work"], ids=lambda r: r["name"])
def test_a_runner_that_lives_on_learns_of_the_stop_within_a_bounded_wait(runner):
    """Its loop waits ON the stop for a bounded time, or asks for it and
    sleeps a bounded time: a loop that does neither goes on until the
    deadline's thread leaves for it (worker.STOP_BUDGET_S), its unit cut."""
    how = stages.stop_in_loop(stages.function(runner["runs"]))
    if runner.get("waits_for_the_stop"):
        assert how == "ends", "the deadline's thread has no loop: it waits for the stop itself"
        return
    assert how in ("wait", "poll"), f"{runner['runs']}: a loop that neither waits on a stop nor asks for one"


def test_a_loop_that_asks_nothing_is_seen():
    # the reading can fail: the same function over three loops written here
    def how(src: str) -> str:
        return stages.stop_in_loop(ast.parse(src).body[0])
    assert how("def f(stop):\n    while not stop.wait(5):\n        work()\n") == "wait"
    assert how("def f(stop):\n    while not stop.is_set():\n        work()\n        time.sleep(2)\n") == "poll"
    assert how("def f(stop, sleep):\n    while not stop():\n        work()\n        sleep(60)\n") == "poll"
    assert how("def f():\n    while True:\n        work()\n        time.sleep(2)\n") == "none"
    assert how("def f(q):\n    while True:\n        work(q.get())\n") == "none"
    assert how("def f():\n    work()\n") == "ends"


# ---- a stage that makes no progress is said -----------------------------------

#: the units of work the no-progress watch is NOT told of. A number that only
#: goes down: a bounded pass that says its own lines is not a stage standing
#: unseen, but it is not seen by the one thing that says a stall either.
NOT_NOTED = 3


def _stage_names() -> set[str]:
    """`STAGES = {"rdf": stage_rdf, ...}` of app/node/worker.py, read from the file."""
    for node in stages.tree_of(WORKER).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "STAGES":
            return {k.value for k in node.value.keys}
    raise AssertionError("app/node/worker.py has no STAGES")


def test_every_document_stage_is_a_unit_of_the_table():
    assert _stage_names() <= {u["stage"] for u in UNITS}
    assert len(UNITS) == len({u["stage"] for u in UNITS})


@pytest.mark.parametrize("unit", UNITS, ids=lambda u: u["stage"])
def test_a_unit_runs_on_its_runner_and_a_noted_one_is_noted(unit):
    runner = next(r for r in RUNNERS if r["name"] == unit["runner"])
    through = unit["through"].rsplit(":", 1)[1]
    assert through in stages.calls(stages.function(runner["runs"])), \
        f"{runner['runs']} does not call {through}"
    assert unit["progress"] in ("noted", "pass") and unit["unit"].strip()
    if unit["progress"] == "noted":
        noter = stages.function(unit.get("noted_by", unit["through"]))
        told = [n for n in ast.walk(noter) if isinstance(n, ast.Attribute) and n.attr == "step"
                and getattr(n.value, "id", "") == "stage_progress"]
        assert told, f"{unit['stage']}: {noter.name} does not tell app/node/stage_progress.py of its steps"
        if "noted_by" in unit:
            # ...and what the runner calls goes through the one that notes it
            assert noter.name in stages.calls(stages.function(unit["through"]))


def test_the_units_not_noted_only_go_down():
    assert sum(u["progress"] == "pass" for u in UNITS) == NOT_NOTED


# ---- no wait without a bound --------------------------------------------------
#
# CLAUDE.md: "A pipeline thread NEVER waits without a bound on an optional
# subsystem" — the parse pool hung with its children gone and pubmed stopped
# dead for hours. tools/stages.py finds every wait WRITTEN without a bound;
# each is named here with what it is. Four of the kinds are checked against
# the code, so a reason cannot be a word:
#
#   done     the future is already done on this line: the lines above waited
#            for it with a bound, or took it from `done`
#   killed   the child was killed on the lines above: the wait reaps it
#   threads  a future of this function's own thread pool: the work is this
#            process's, and its bound is that work's own (a request's timeout)
#   ours     a method of ours that happens to be called `result`, bounded inside
#   stop     the stop itself, waited for by the thread that bounds it
#   life     a child whose end is what its parent is for (a guard, a wrapper)
#   daemon   a daemon thread's wait for its next item; it holds nothing
#   lock     a lock taken and released by one thread within one call
#   tests    waited for by tests alone
#   OPEN     ANOTHER PROCESS, with no bound: a pool child, a `cp`. The kernel
#            killing the child ends the wait (BrokenProcessPool, an exit code);
#            a child that HANGS does not. No fixed time is right for a copy of
#            a terabyte or an index build of an hour: the bound these want is
#            on PROGRESS (pool_progress says a part in flight, in the worker).

WAITS: dict[str, tuple[int, str]] = {
    "acquire.block_origin:BlockOrigin.many_with.many.routed.settle:result": (1, "threads"),
    "acquire.cellar:listing:result": (1, "threads"),
    "acquire.cellar:TreeUnits._prepare_bulk.run_listing:result": (1, "done"),
    "acquire.range_origin:RangeOrigin.many_with.many.routed.settle:result": (1, "threads"),
    "acquire.transport_https:_fetch_segmented:result": (1, "threads"),
    "surfaces.api_commands:run:communicate": (1, "killed"),
    "ask.preview:_render:wait": (2, "killed"),
    "ask.cancel:while_connected:result": (1, "done"),
    # the scan's writer thread (main d3c2257, 2026-12-18): the batch's commit,
    # which the scan's own thread did itself until then, and its connection closed
    "engines.discovery:_Pipeline._settle:result": (1, "threads"),
    "engines.discovery:_Pipeline.finish:result": (1, "threads"),
    "engines.embed_select:_items:result": (1, "threads"),
    "engines.embeddings:_send_texts:result": (1, "threads"),
    "format.file_copy:_cp:run": (1, "OPEN"),
    "hold.carry:_copy_tree:run": (1, "OPEN"),
    "hold.check:_weighed.settled:result": (1, "threads"),
    "hold.figure_embed:build.take:result": (1, "threads"),
    "hold.figure_embed:build:result": (1, "threads"),
    "hold.figures:reproduced:result": (1, "threads"),
    "hold.model_pass:run_turn.land:result": (1, "threads"),
    "hold.model_pass:run_turn:result": (3, "threads"),
    "hold.seed:_copy_parts:result": (1, "threads"),
    # B1's hashing pool (2026-12-21): its own threads reading files, each group stored as it is done
    "hold.part_store:_hashed_groups:as_completed": (1, "threads"),
    "hold.part_store:_hashed_groups:result": (1, "done"),
    "hold.sources:_metered_clone:wait": (1, "killed"),
    "hold.truncate:derive_vectors:result": (1, "threads"),
    "store.lance_child:_call:result": (1, "OPEN"),
    "store.lance_child:create_index:result": (1, "OPEN"),
    "ask.language_plan:plan:result": (1, "ours"),
    "surfaces.louise:cmd_node_start:wait": (1, "killed"),
    "engines.model_load:_publish_forever:get": (1, "daemon"),
    "pack.build:_held_index.parts_from:result": (1, "threads"),
    "pack.build:writer_answer:result": (1, "OPEN"),
    "pack.build:_spool_in_threads:result": (1, "threads"),
    "pack.build:_pack_slices.commit_written:result": (1, "threads"),
    "engines.parallel:each_part:result": (1, "OPEN"),
    "engines.parallel:each_part_unordered:wait": (1, "OPEN"),
    "engines.parallel:each_part_unordered:result": (1, "done"),
    "engines.parallel:compute_pages:result": (1, "done"),
    "plugins.cursor:_scrubber:get": (1, "daemon"),
    "plugins.cursor:scrub_join:join": (1, "tests"),
    "plugins.cursor:Progress.resume_at:result": (1, "threads"),
    "plugins.cursor:Progress._promote_positions:result": (1, "done"),
    "plugins.wikidata.entities:build.read:result": (1, "threads"),
    "plugins.wikidata.pack:_decompressed:wait": (1, "killed"),
    "plugins.wikidata.pack:_build_parallel.answered:result": (1, "done"),
    "plugins.wikidata.pack:_build_parallel.answer_of:result": (1, "done"),
    "plugins.wikidata.pack:_build_parallel.raise_failed:result": (1, "done"),
    "ask.question_kind:_remember:result": (1, "done"),
    "rage.h2_threads:LockedH2.get_next_available_stream_id:acquire": (1, "lock"),
    "refs.wikisource_readings:count_stream:result": (2, "OPEN"),
    "ask.retrieval:_search_one_collection:join": (1, "threads"),
    "ask.retrieval:_RerankQueues.result:result": (2, "threads"),
    "ask.retrieval:federated_search:as_completed": (1, "threads"),
    "ask.retrieval:federated_search:result": (1, "done"),
    "node.scheduled_checks:run_one:wait": (2, "killed"),
    "transfer.pool:run_pool:wait": (1, "threads"),
    "transfer.pool:run_pool:result": (1, "done"),
    "store.vector_place:_copy:result": (1, "threads"),
    "node.worker:_leave_at_stop_deadline:wait": (1, "stop"),
    "node.worker_embed:_embed_parallel.collect_write:result": (1, "threads"),
    "node.worker_embed:_embed_parallel:wait": (1, "threads"),
    "node.worker_embed:_embed_parallel:result": (1, "done"),
    "node.worker_guard:_loop:wait": (1, "life"),
    "node.working_state:run:wait": (1, "life"),
}

#: the waits on another process with no bound. A number that only goes down.
OPEN_WAITS = 9

_KINDS = ("done", "killed", "threads", "ours", "stop", "life", "daemon", "lock", "tests", "OPEN")
_DONE = ("done", ".exception()", "as_completed", "wait(", "deadline", "failed()", "until")


def _key(w: stages.Wait) -> str:
    return f"{w.module}:{w.within}:{w.kind}"


def test_no_wait_is_written_without_a_bound_but_the_ones_named_here():
    found = Counter(_key(w) for w in stages.waits())
    named = {k: n for k, (n, _why) in WAITS.items()}
    new = {k: n for k, n in found.items() if n > named.get(k, 0)}
    assert new == {}, ("a wait with no timeout: give it one, or name it in WAITS with what it is "
                       "(python -m tools.stages --waits)")
    gone = {k: n for k, n in named.items() if n > found.get(k, 0)}
    assert gone == {}, "named in WAITS and no longer written: remove it"
    assert all(why in _KINDS for _n, why in WAITS.values())


def test_the_waits_on_another_process_only_go_down():
    assert sum(n for n, why in WAITS.values() if why == "OPEN") == OPEN_WAITS


def _above(w: stages.Wait, lines: int = 9) -> str:
    src = stages.source_of(w.module).splitlines()
    return "\n".join(src[max(0, w.line - lines):w.line])


@pytest.mark.parametrize("wait", [w for w in stages.waits() if WAITS.get(_key(w), (0, ""))[1] == "killed"],
                         ids=_key)
def test_a_wait_said_to_follow_a_kill_follows_one(wait):
    assert re.search(r"\bkill\(|SIGKILL", _above(wait)), f"l.{wait.line}"


@pytest.mark.parametrize("wait", [w for w in stages.waits() if WAITS.get(_key(w), (0, ""))[1] == "done"],
                         ids=_key)
def test_a_future_said_to_be_done_was_waited_for_on_the_lines_above(wait):
    assert any(word in _above(wait) for word in _DONE), f"l.{wait.line}"


def _own_starts(w: stages.Wait) -> set[str]:
    top = w.within.split(".")[0]
    return {s.kind for s in stages.starts() if s.module == w.module and s.within.split(".")[0] == top}


@pytest.mark.parametrize("wait", [w for w in stages.waits() if WAITS.get(_key(w), (0, ""))[1] == "threads"],
                         ids=_key)
def test_a_wait_said_to_be_on_threads_is_not_on_another_process(wait):
    module = {s.kind for s in stages.starts() if s.module == wait.module}
    assert module & {"thread", "threads"}, "the module starts no thread"
    assert not _own_starts(wait) & {"processes", "process", "child"}, \
        "the function starts a process: say which this wait is on"


@pytest.mark.parametrize("wait", [w for w in stages.waits() if WAITS.get(_key(w), (0, ""))[1] == "OPEN"],
                         ids=_key)
def test_a_wait_said_to_be_on_another_process_is(wait):
    module = {s.kind for s in stages.starts() if s.module == wait.module}
    assert module & {"processes", "process", "child"} or "subprocess" in wait.text


def test_the_reading_finds_a_wait_with_no_bound_and_not_one_with(tmp_path):
    pkg = tmp_path / "probe"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "a.py").write_text(
        "import subprocess\n"
        "from concurrent.futures import wait\n"
        "def open_ones(fut, ev, th, q, proc, futs):\n"
        "    fut.result()\n    ev.wait()\n    th.join()\n    q.get()\n    proc.communicate()\n"
        "    subprocess.run(['cp', 'a', 'b'])\n    wait(futs)\n"
        "def bounded(fut, ev, th, q, proc, futs, d):\n"
        "    fut.result(timeout=5)\n    ev.wait(5)\n    th.join(timeout=5)\n    q.get(timeout=1)\n"
        "    proc.communicate(timeout=5)\n    subprocess.run(['cp', 'a', 'b'], timeout=60)\n"
        "    wait(futs, timeout=5)\n    d.get('key')\n    ', '.join(['a'])\n")
    found = stages.waits(pkg)
    assert Counter(w.within for w in found) == {"open_ones": 7}
    assert {w.kind for w in found} == {"result", "wait", "join", "get", "communicate", "run"}


# ---- the cores are counted in one place ---------------------------------------

def test_the_cores_of_the_machine_are_read_through_config_available_cpus():
    """`os.cpu_count()` sees the HOST: a container capped at 4 of 12 cores
    read 12 and ran 11 parse children in 4 cores' time (config.available_cpus,
    München's profile 2026-10-24). Three places still asked it until
    2026-12-18: `figures embed`'s threads, a snapshot's figure roots, the text
    leg's searches at once."""
    asking: Counter = Counter()
    for module in stages.module_names():
        if "cpu_count" not in stages.source_of(module):
            continue
        for n in ast.walk(stages.tree_of(module)):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "cpu_count":
                asking[module] += 1
    assert dict(asking) == {"store.config": 1}, \
        "os.cpu_count() counts the host's cores, not the ones this process may use: config.available_cpus()"


# ---- what keeps a verb clear of a runner (stage 6a; 07 §7.7) -------------------
#
# A rename, a forget, a carry holds the collection's write lock. The lock
# means something only for a writer that asks it: on 2026-12-19 about ten
# threads of the worker wrote a collection's folder and asked nothing — the
# maintainers, the publisher, the settling of runs, the jobs, the claim
# index, the seeder — each found by an incident or by reading, one at a
# time. The column `clear` of a runner's row names what keeps a verb clear
# of it, and these hold each word to the code.

#: the call a kind's function makes, as written in the code
DOOR_CALLS = {
    "holder": {"lock_mod.take", "at_work.took"},
    "unit": {"at_work.unit"},
    "working": {"at_work.working"},
    "writing": {"at_work.writing", "at_work.may_write", "_door"},
    "lock": {"lock_mod.take", "lock_mod.take_waiting"},
    "follows": {"db.keep_open", "db.stale"},
}
KINDS = {*DOOR_CALLS, "joined", "child", "maker", "none", "open"}
#: the kinds under which a runner may write a collection's folder
WRITES_UNDER = {"holder", "joined", "unit", "working", "writing", "lock", "child", "maker"}
#: what opens a collection for writing: a runner that reaches one of these says under what
OPENS = {"store.db:connect", "hold.lock:take"}

#: THE DEBT, WHICH ONLY GOES DOWN: the runners that write a collection's
#: folder with nothing that keeps a verb clear of them
OPEN_TODAY = 0


def _clear(runner: dict) -> list[tuple[str, str, str]]:
    out = []
    for entry in runner["clear"]:
        kind, _, rest = entry.partition(" ")
        spec, _, more = rest.partition(" ")
        out.append((kind, spec, more))
    return out


@pytest.mark.parametrize("runner", RUNNERS, ids=lambda r: r["name"])
def test_a_runner_says_what_it_writes_and_what_keeps_a_verb_clear_of_it(runner):
    assert runner.get("writes", "").strip(), "what it writes under a collection's folder, or \"nothing …\""
    entries = _clear(runner)
    assert entries, "what keeps a verb clear of it"
    for kind, spec, _ in entries:
        assert kind in KINDS, f"{kind!r} is not a kind app/stages.toml names"
        assert (spec == "") == (kind in ("none", "open")), f"{kind} {spec!r}: a function, but for none and open"
    kinds = {k for k, _, _ in entries}
    if "none" in kinds:
        assert kinds == {"none"} and runner["writes"].startswith("nothing"), "none stands alone"
    if runner["writes"].startswith("nothing"):
        assert not kinds & WRITES_UNDER, "it writes nothing, and names what it writes under"
    else:
        assert kinds & (WRITES_UNDER | {"open"}), "it writes, under nothing named"


@pytest.mark.parametrize("runner", RUNNERS, ids=lambda r: r["name"])
def test_the_door_a_row_names_is_in_the_code_and_reached_from_what_the_row_runs(runner):
    reached = None
    for kind, spec, more in _clear(runner):
        if kind in ("none", "open"):
            continue
        fn = stages.function(spec)                      # it exists
        written = stages.dotted_calls(fn)
        if kind in DOOR_CALLS:
            assert written & DOOR_CALLS[kind], \
                f"{spec} is named as {runner['name']}'s {kind} and calls none of {sorted(DOOR_CALLS[kind])}"
        elif kind == "joined":
            source = ast.get_source_segment(stages.source_of(spec.partition(":")[0]), fn) or ""
            assert re.search(rf"\b{re.escape(more)}\b", source) and ".join(" in source, \
                f"{spec} does not wait for the thread it reads from {more}"
            started = _worker_threads()[runner["name"]]
            assert more in (ast.get_source_segment(stages.source_of(started.module),
                                                   stages.function(f"{started.module}:{started.within.split('.')[0]}")) or ""), \
                f"{runner['name']} is not kept in {more} where it is started ({started.within})"
            continue
        elif kind == "child":
            assert any(c.rsplit(".", 1)[-1] == "Popen" for c in written), f"{spec} starts no child process"
        if more == "handed":
            # the door is given to the runner where it is made: the runner calls what it was given
            own = stages.reach(runner["runs"], depth=3)
            assert any("self.door" in stages.dotted_calls(stages._defs(k.partition(":")[0])[k.partition(":")[2]])
                       for k in own), f"{runner['name']} is handed a door by {spec} and calls none"
            continue
        if reached is None:
            reached = stages.reach(runner["runs"], depth=6)
        assert spec in reached, f"{spec} is not reached from {runner['runs']} (a static reading: " \
                                f"name the function that is)"


def _imported(module: str) -> set[str]:
    """The modules under app/ that `module` imports, at its top or inside a function."""
    return {m for m, _function in stages._aliases(module).values()}


def test_the_worker_s_parts_stand_under_its_loop():
    """The worker's one module was divided by script, a row a part
    (tools/layout_moves.toml, stage 6c), each row taking what its roots use
    that was still in the worker — so a later part names an earlier one and
    never the reverse. Held here: no part imports the loop's module (the
    cycle a careless edit would make, which Python would meet only where the
    import runs), what the runners share imports none of them, and the loop
    imports every one — nothing of the worker is reached by a side door."""
    loop, *parts = stages.worker_modules()
    assert loop == stages.WORKER and len(parts) >= 10, parts
    assert all(m.startswith("node.worker_") and m != "node.worker_guard" for m in parts)
    assert {m: sorted(_imported(m) & {loop}) for m in parts if loop in _imported(m)} == {}
    assert _imported("node.worker_shared") & set(parts) == set()
    assert set(parts) <= _imported(loop)
    # and the worker's threads are started in more than one of them: a rule read off the loop's file
    # alone no longer sees every start (`_worker_threads` reads them all)
    started = {s.module for s in stages.starts() if s.kind == "thread" and s.module in {loop, *parts}}
    assert loop in started and len(started) > 1, started


def test_a_bare_name_is_a_function_its_caller_can_see(tmp_path):
    """The reading follows a called name to the module's function of that
    name. One nested in ANOTHER function is not that: nothing outside its
    encloser can call it by its name, and it is reached through the encloser,
    which is walked with what is inside it. `_mode_models` says its lines
    through a local `log`, and was read as calling the `log` inside
    `_read_log`, which opens a collection — the first of the name in
    app/node/worker_models.py once the worker's parts were made (2026-12-19)."""
    pkg = tmp_path / "toy"
    pkg.mkdir()
    (pkg / "m.py").write_text(
        "def opener():\n    def log(m):\n        opens(m)\n    return log\n\n\n"
        "def opens(m):\n    pass\n\n\n"
        "def runner():\n    log = print\n    log('x')\n\n\n"
        "def maker():\n    say = opener()\n    say('y')\n\n\n"
        "def own():\n    def helper():\n        opens(1)\n    def run():\n        helper()\n    run()\n",
        encoding="utf-8")
    assert "m:opens" not in stages.reach("m:runner", package_dir=pkg), "a local of another function's inner name"
    assert "m:opens" in stages.reach("m:maker", package_dir=pkg), "through the function that makes it"
    assert "m:opens" in stages.reach("m:own", package_dir=pkg), "its own nested functions, one calling the other"
    assert "m:opens" in stages.reach("m:own.run", package_dir=pkg), "a nested runner sees its encloser's"


@pytest.mark.parametrize("runner", [r for r in RUNNERS if not {k for k, _, _ in _clear(r)} & WRITES_UNDER],
                         ids=lambda r: r["name"])
def test_a_runner_that_names_nothing_to_write_under_opens_no_collection(runner):
    """`none`, and a reader that only `follows`: its code reaches no opening
    of a manifest for writing and takes no lock — or, a reader, it opens one
    and makes none (`db.connect(make=False)`)."""
    reached = stages.reach(runner["runs"], depth=4)
    opened = OPENS & set(reached)
    if {k for k, _, _ in _clear(runner)} == {"follows"}:
        fn = stages.function(runner["runs"])
        connects = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and stages.dotted(n.func) == "db.connect"]
        assert connects and all(any(k.arg == "make" and isinstance(k.value, ast.Constant) and k.value.value is False
                                    for k in c.keywords) for c in connects), \
            f"{runner['name']} reads: every connection it opens is `db.connect(…, make=False)`"
        opened -= {"store.db:connect"}
    assert not opened, f"{runner['name']} says it writes nothing under a collection's folder and reaches " \
                       f"{sorted(opened)} (from {[reached[o] for o in sorted(opened)]})"


def test_the_runners_nothing_keeps_a_verb_clear_of_only_go_down():
    open_now = [r["name"] for r in RUNNERS if any(k == "open" for k, _, _ in _clear(r))]
    assert len(open_now) <= OPEN_TODAY, f"a runner was added to the debt: {open_now}"
    assert len(open_now) == OPEN_TODAY, f"the debt went down to {len(open_now)}: lower OPEN_TODAY"


def test_the_reach_follows_a_call_through_a_module_s_name_and_through_self():
    """The reading the rules above stand on, held to three chains of the
    code as it is: through an imported module's name, through a function
    imported by name, through `self`."""
    worker = stages.reach("node.worker_publish:_stats_publisher", depth=4)
    assert worker.get("share.seeder:sync") == "node.worker_publish:_stats_publisher"
    assert "share.seeder:_door" in worker and "store.at_work:may_write" in worker
    assert "hold.model_pass:run_turn" in stages.reach("hold.model_pass:Pass.run", depth=2)
    assert "node.scheduled_checks:run_one" in stages.reach("node.scheduled_checks:loop", depth=4), "handed to a call by name"
    assert "hold.update:run_child" in stages.reach("node.worker_maintain:_update_keeper", depth=4), "named without being called"
    assert not OPENS & set(stages.reach("node.worker:_watch_stop_request", depth=4))


def test_the_net_tells_a_husk_from_a_collection_made_again(tmp_path):
    """tests/conftest.py `husks_left`: of the folders a forget or a rename
    took away, one that is there again with a `state/` and no Codex is what
    a writer left behind the verb; one a maker made again is not; one that
    stayed gone is not."""
    from tests.conftest import husks_left
    root = tmp_path / "collections"
    (root / "husk" / "state" / "share").mkdir(parents=True)
    (root / "husk" / "state" / "lock").write_text("{}")
    (root / "made-again" / "shard").mkdir(parents=True)
    (root / "made-again" / "shard" / "codex.json").write_text("{}")
    (root / "made-again" / "state").mkdir()
    assert husks_left([root / "husk", root / "made-again", root / "gone", root / "husk"]) == {
        str(root / "husk"): ["state/lock"]}
