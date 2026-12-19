"""WHICH SWITCH HOLDS WHICH FETCH: THE TABLE IS WHOLE, IT IS THE CODE, AND
THE DOOR ANSWERS BY IT (app/fetch_switches.toml, app/store/fetch_switches.py;
docs/notes/architecture-layout.md §5.8, door 2).

Six things say "not now" to a download and eight things on the node
download. The record's omission is always the same one — a switch read
where a fetch starts and not while it runs, or by five fetchers and not the
sixth — and each fix was tested where it happened. These tests are over
every cell:

  every fetcher answers for every switch, before and in flight
  a heeded cell is read where its row says, by the spelling it names
  a cell nobody decided is counted, and the count only goes down
  a fetch's stop is composed in one place, from its row
  `node_state.FETCH` is asked through the door
  the door answers each fetcher by its row, and unread is never a yes
"""
from __future__ import annotations

import ast
import re
import threading
from pathlib import Path

import pytest

from app.store import fetch_switches as fs
from tools import stages

REPO = Path(__file__).resolve().parents[1]
#: the worker's files: its own module and the parts it was divided into (tools/stages.py)
WORKER_FILES = [f"app/{m.replace('.', '/')}.py" for m in stages.worker_modules()]
SWITCHES = {s.name: s for s in fs.switches()}
FETCHERS = fs.fetchers()
CELLS = [(f, phase, s) for f in FETCHERS for phase in fs.PHASES for s in fs.switches()
         if not (phase == fs.BEFORE and s.ends_only)]


def _cell_id(cell) -> str:
    f, phase, s = cell
    return f"{f.name}.{phase}.{s.name}"


def _function(path: str, name: str) -> str:
    """The source of function `name` of the file at `path` (top level or nested)."""
    text = (REPO / path).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return ast.get_source_segment(text, node) or ""
    raise AssertionError(f"{path} has no function {name}")


def _worker_function(name: str) -> str:
    """The source of the worker's function `name`, in whichever of its files it is."""
    for path in WORKER_FILES:
        try:
            return _function(path, name)
        except AssertionError:
            continue
    raise AssertionError(f"the worker has no function {name}")


def _at(where: str) -> tuple[str, str]:
    path, _, function = where.partition(":")
    return path, function


# ---- the table is whole -------------------------------------------------------

def test_the_names_of_the_table_are_the_names_of_the_door():
    assert [s.name for s in fs.switches()] == [fs.STOP, fs.PAUSE, fs.GONE, fs.MODE, fs.FREEZE, fs.ORIGIN_OFF]
    assert [f.name for f in FETCHERS] == [fs.CORPUS, fs.ARCHIVE, fs.INTAKE, fs.UPDATE, fs.HISTORY,
                                          fs.SOURCE_REFRESH, fs.SOURCE_FIRST, fs.ANCHOR]
    assert len({f.name for f in FETCHERS}) == len(FETCHERS), "a fetcher has one row"
    for s in fs.switches():
        assert s.what and s.says, f"{s.name}: what it is, and the sentence that says so"
    for f in FETCHERS:
        assert f.what and f.unit, f"{f.name}: what it fetches, and the unit it ends at"


@pytest.mark.parametrize("cell", CELLS, ids=_cell_id)
def test_every_fetcher_answers_for_every_switch_before_and_in_flight(cell):
    f, phase, s = cell
    key = f"{phase}.{s.name}"
    heeded, unheeded = s.name in f.heeds(phase), key in f.unheeded
    assert heeded != unheeded, (
        f"{f.name}: {key} must be in the row's `{phase}` list or in its `unheeded` table with the reason, "
        f"and not both — a switch a fetcher has no answer for is how each of the record's omissions began")
    if unheeded:
        kind, _, why = f.unheeded[key].partition(":")
        word = kind.split()[0]
        assert word in fs.UNHEEDED and why.strip(), f"{f.name}: {key}: `{f.unheeded[key]}`"
        if word == "through":
            other = kind.split()[1]
            assert other in f.heeds(phase), f"{f.name}: {key} is heeded through {other}, which the row must heed"
        else:
            assert kind == word, f"{f.name}: {key}: `{kind}`"


def test_no_cell_is_stated_for_a_switch_that_does_not_exist():
    for f in FETCHERS:
        for phase in fs.PHASES:
            assert set(f.heeds(phase)) <= set(SWITCHES), f.name
            assert len(set(f.heeds(phase))) == len(f.heeds(phase)), f"{f.name}: a switch twice in `{phase}`"
        assert not any(SWITCHES[s].ends_only for s in f.before), \
            f"{f.name}: a switch that only ENDS what runs holds nothing back before a start"
        for key in list(f.reads) + list(f.unheeded):
            phase, _, switch = key.partition(".")
            assert phase in fs.PHASES and switch in SWITCHES, f"{f.name}: `{key}`"
        for key in f.reads:
            phase, _, switch = key.partition(".")
            assert switch in f.heeds(phase), f"{f.name}: `{key}` names a reader of a switch the row does not heed"


# ---- the table is the code ----------------------------------------------------

HEEDED = [c for c in CELLS if c[2].name in c[0].heeds(c[1])]


@pytest.mark.parametrize("cell", HEEDED, ids=_cell_id)
def test_a_heeded_switch_is_read_where_its_row_says(cell):
    """By the door — the function the row names for the phase asks with the
    fetcher's own name, and the door answers by the row — or by the
    function's own reader, in the spelling the row gives."""
    f, phase, s = cell
    own = f.reads.get(f"{phase}.{s.name}")
    if own is None:
        path, function = _at(f.before_at if phase == fs.BEFORE else f.in_flight_at)
        const = f.name.upper().replace("-", "_")
        source = _function(path, function)
        assert f"fetch_switches.{const}" in source or f"fs.{const}" in source, (
            f"{f.name}: {phase}.{s.name} is heeded through the door, so {path} `{function}` must ask it as "
            f"fetch_switches.{const} — or the row names the function's own reader in `reads`")
        assert getattr(fs, const) == f.name
    else:
        where, _, spelling = own.partition(": ")
        path, function = _at(where)
        assert spelling and spelling in _function(path, function), (
            f"{f.name}: {phase}.{s.name} is said to be read by `{spelling}` in {path} `{function}`, "
            f"and that function does not hold it")


def test_the_cells_nobody_decided_are_counted_and_only_go_down():
    """`reading`: architecture's reading of a rule nobody wrote, the
    operator's to overrule. `open`: nobody decided, or nobody measured.
    A cell leaves these lists when a document says its rule (then the row
    says `not:` with the sentence, or heeds the switch); none is added."""
    kinds: dict[str, list[str]] = {"reading": [], "open": []}
    for f in FETCHERS:
        for key, why in f.unheeded.items():
            word = why.split(":")[0].split()[0]
            if word in kinds:
                kinds[word].append(f"{f.name}.{key}")
    assert sorted(kinds["open"]) == sorted([
        "history.before.freeze", "history.before.origin-off",
        "history.in_flight.freeze", "history.in_flight.origin-off"])
    assert sorted(kinds["reading"]) == sorted([
        "source-first.before.freeze", "source-first.in_flight.freeze",
        "anchor.before.freeze", "anchor.in_flight.freeze",
        "anchor.in_flight.stop", "anchor.in_flight.pause", "anchor.in_flight.gone", "anchor.in_flight.mode"])


# ---- one place ----------------------------------------------------------------

def test_a_fetch_s_stop_is_composed_in_one_place():
    """The four fetches the worker stops by events put no stop together
    themselves, and nothing but `_fetch_stop` builds a stop on the event of
    the node's mode."""
    for function in ("_acquire_worker", "_archive_worker", "_intake_stop", "_history_stop"):
        assert "_AnyStop(" not in _worker_function(function), function
    carrying = {"_paused", "_own_pause_event", "_acquire_off_event", "_gone_event"}
    built, stops = [], 0
    for path in WORKER_FILES:
        tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
        inside: dict[int, str] = {}
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for n in ast.walk(fn):
                    inside.setdefault(id(n), fn.name)
        for call in ast.walk(tree):
            # `_AnyStop(…)` where it is defined, `worker_shared._AnyStop(…)` from another of the worker's files
            if isinstance(call, ast.Call) and "_AnyStop" in (getattr(call.func, "id", ""), getattr(call.func, "attr", "")):
                stops += 1
                names = {n.id for a in call.args for n in ast.walk(a) if isinstance(n, ast.Name)} \
                    | {n.attr for a in call.args for n in ast.walk(a) if isinstance(n, ast.Attribute)}
                if names & carrying:
                    built.append(f"{path}:{inside.get(id(call), '<module>')}")
    assert stops, "the reading found where the worker puts a stop together"
    assert built == [], f"a stop on a fetch switch's event is built outside `_fetch_stop`: {built}"


def test_whether_the_mode_fetches_is_asked_through_the_door():
    """`node_state.FETCH` in app/: the door, and the one place that asks the
    MODE ALONE whether the node runs at all (the vector leg's settle, which a
    profile never limits: app/node/worker.py `_settle_for_search`)."""
    named: dict[str, int] = {}
    for path in sorted((REPO / "app").rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        if rel in ("app/store/node_state.py", "app/store/fetch_switches.py"):
            continue
        # the constant itself: `node_state.FETCH_TRIAL_KEY` is another name
        n = len(re.findall(r"node_state\.FETCH\b", path.read_text(encoding="utf-8")))
        if n:
            named[rel] = n
    assert named == {"app/node/worker_publish.py": 1}, named
    assert "node_state.mode_runs(node_state.worker_state(), node_state.FETCH)" \
        in _function("app/node/worker_publish.py", "_settle_runs_for_search"), \
        "the one use left is the settle's, of the mode alone"


def test_a_fetcher_with_no_row_is_refused():
    with pytest.raises(KeyError, match="is not a fetcher"):
        fs.held("a-new-download", "gutenberg")
    with pytest.raises(KeyError):
        fs.in_flight("a-new-download")


# ---- the door answers by the row ----------------------------------------------

@pytest.fixture
def store(isolated_config):
    from app.store import node_state
    node_state.set_worker_state("running")
    return node_state


THROWN = (fs.MODE, fs.PAUSE, fs.FREEZE, fs.ORIGIN_OFF)


@pytest.mark.parametrize("fetcher", FETCHERS, ids=lambda f: f.name)
@pytest.mark.parametrize("phase", fs.PHASES)
def test_the_door_holds_a_fetcher_by_each_switch_its_row_heeds_and_by_no_other(store, fetcher, phase):
    name = "held-by-its-row"
    assert fs.held(fetcher.name, name, phase=phase) is None, "nothing thrown: it may fetch"
    assert fs.held(fetcher.name, name, phase=phase, at=fs.read()) is None
    for switch in THROWN:
        if switch == fs.MODE:
            store.set_worker_state("seed-only")
        elif switch == fs.PAUSE:
            store.set_paused(name, True, by="test")
        elif switch == fs.FREEZE:
            store.set_frozen(name, True, by="test")
        try:
            got = fs.held(fetcher.name, name, phase=phase, origin_on=switch != fs.ORIGIN_OFF)
            assert got == (switch if switch in fetcher.heeds(phase) else None), \
                f"{fetcher.name} {phase}: {switch} thrown"
            if switch in (fs.PAUSE, fs.FREEZE):
                assert fs.held(fetcher.name, "another", phase=phase) is None, "one collection's switch is its own"
        finally:
            store.set_worker_state("running")
            store.set_paused(name, False, by="test")
            store.set_frozen(name, False, by="test")


def test_the_first_switch_thrown_in_the_row_s_order_is_the_one_named(store):
    store.set_paused("both", True, by="test")
    store.set_frozen("both", True, by="test")
    row = fs.row(fs.SOURCE_REFRESH)
    assert row.before.index(fs.PAUSE) < row.before.index(fs.FREEZE)
    assert fs.held(fs.SOURCE_REFRESH, "both") == fs.PAUSE
    store.set_worker_state("paused")
    assert fs.held(fs.SOURCE_REFRESH, "both") == fs.MODE


def test_switches_that_cannot_be_read_are_never_a_yes(store, monkeypatch):
    def broken(*a, **k):
        raise OSError("disk I/O error")
    monkeypatch.setattr(store, "connect", broken)
    for f in FETCHERS:
        assert fs.held(f.name, "any") == fs.UNREAD, f.name
    with pytest.raises(OSError):
        fs.read()


def test_one_reading_serves_a_whole_beat(store, monkeypatch):
    """A beat reads the store once and asks per collection: the cost is the
    beat's, not the list's."""
    store.set_paused("p", True, by="test")
    store.set_frozen("f", True, by="test")
    at = fs.read()
    assert at.state == "running" and fs.read(state="seed-only").state == "seed-only"
    opened = []
    monkeypatch.setattr(store, "connect", lambda *a, **k: opened.append(1))
    assert [fs.held(fs.INTAKE, n, at=at) for n in ("p", "f", "x")] == [fs.PAUSE, fs.FREEZE, None]
    assert fs.holding(fs.INTAKE, at) == (frozenset({"p"}), frozenset({"f"}))
    assert fs.holding(fs.HISTORY, at) == (frozenset({"p"}), frozenset()), "a row that does not heed the freeze"
    assert opened == []


# ---- the worker's stop, from the row ------------------------------------------

@pytest.fixture
def events(monkeypatch):
    """The worker's events, each a fresh one, for a collection of this test:
    (where a fetch's stop is put together, the collection's name)."""
    from app.node import worker_acquire, worker_shared
    name = "stop-from-its-row"
    for d in (worker_acquire._own_pauses, worker_acquire._gone):
        monkeypatch.setitem(d, name, threading.Event())
    monkeypatch.setattr(worker_shared, "_frozen_events", {name: threading.Event()})
    monkeypatch.setattr(worker_shared, "_acquire_off_events", {name: threading.Event()})
    monkeypatch.setattr(worker_shared, "_paused", threading.Event())
    monkeypatch.setattr(worker_shared, "_stop", threading.Event())
    return worker_acquire, name


def test_every_switch_of_the_table_has_the_event_that_carries_it(events):
    worker, name = events
    seen = [worker._switch_event(s.name, name) for s in fs.switches()]
    assert len({id(e) for e in seen}) == len(seen), "one event per switch"
    with pytest.raises(KeyError, match="no event carries"):
        worker._switch_event("a-new-switch", name)


@pytest.mark.parametrize("fetcher", (fs.CORPUS, fs.ARCHIVE, fs.INTAKE, fs.HISTORY))
def test_the_worker_s_stop_is_its_row_in_its_row_s_order(events, fetcher):
    worker, name = events
    row = fs.row(fetcher)
    more = threading.Event()
    stop = worker._fetch_stop(fetcher, name, more)
    assert list(stop.of) == list(row.in_flight)
    assert list(stop._events) == [worker._switch_event(s, name) for s in row.in_flight] + [more]
    assert not stop.is_set()
    for s in fs.switches():
        ev = worker._switch_event(s.name, name)
        ev.set()
        fresh = worker._fetch_stop(fetcher, name)
        assert fresh.is_set() is (s.name in row.in_flight), f"{fetcher}: {s.name}"
        if s.name in row.in_flight:
            assert fresh.fired is ev and fresh.of[s.name] is ev
        ev.clear()
    more.set()
    assert stop.is_set() and stop.fired is more, "an event that is no switch stops it too, and is named"


def test_a_pause_is_named_before_the_retirement_it_causes(events):
    """`_hold_locks` sets the pause's event and THEN retires the collection's
    threads: a fetch that reads both must name the pause, or the resume
    re-arms nothing (app/node/worker.py `_acquire_worker`, the read of 2026-11-26)."""
    worker, name = events
    stop = worker._fetch_stop(fs.CORPUS, name)
    worker._own_pause_event(name).set()
    worker._gone_event(name).set()
    assert stop.is_set() and stop.fired is stop.of[fs.PAUSE]
    for fetcher in (fs.CORPUS, fs.INTAKE, fs.HISTORY):
        row = fs.in_flight(fetcher)
        assert row.index(fs.PAUSE) < row.index(fs.GONE), fetcher


def test_leaving_is_the_pause_and_the_retirement_and_never_the_freeze(events):
    """What a unit that BEGINS something asks (app/share/transport.py `left`):
    the row's switches the table marks `leaves`, apart. A frozen collection
    still applies its producers' withdrawals (docs/notes/collection-freeze.md
    §1); one being paused or forgotten begins nothing."""
    worker, name = events
    assert fs.leaving() == (fs.PAUSE, fs.GONE)
    for fetcher in (fs.INTAKE, fs.HISTORY):
        stop = worker._fetch_stop(fetcher, name)
        assert stop.leaves is not None and not stop.leaves.is_set()
        assert list(stop.leaves._events) == [stop.of[s] for s in fs.leaving()]
    from app.node import worker as loop, worker_shared
    worker._frozen_event(name).set()
    worker_shared._paused.set()
    stop = loop._intake_stop(name)
    assert stop.is_set() and not stop.leaves.is_set(), "a freeze and the node's mode are not leaving"
    for switch in fs.leaving():
        worker._switch_event(switch, name).set()
        assert loop._intake_stop(name).leaves.is_set(), switch
        worker._switch_event(switch, name).clear()
    # a row that heeds neither has nothing to ask apart
    assert worker._fetch_stop(fs.ANCHOR, name).leaves is None
