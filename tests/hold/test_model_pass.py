"""THE MODEL PASS (app/hold/model_pass.py; docs/notes/step-read-stage.md §9):
one unit at a time, two checks a unit (R4), the next prepared while one is
asked (R5), a question first (R1), and idle when nothing is left (rule 6)."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from app.engines import sched as sched_mod
from app.hold import model_pass as mp


class Fake:
    """A producer over `units`: an odd unit needs the model, an even one not."""

    def __init__(self, units, *, name="met-described", model="describer", checks=None,
                 ask=None, blocked=None):
        self.name, self.server, self.model = name, "http://m", model
        self.todo = list(units)
        self.events: list[tuple] = []
        self.committed: list = []
        self.settled: list = []
        self.back: list = []
        self.checks = list(checks or [])
        self._ask = ask
        self._blocked = blocked
        self.ended = 0
        self.prepare_thread: set[str] = set()

    def blocked(self):
        return self._blocked

    def check(self, first):
        self.events.append(("check", first))
        return self.checks.pop(0) if self.checks else "same"

    def next(self):
        if self.back:
            return self.back.pop(0)
        return self.todo.pop(0) if self.todo else None

    def prepare(self, unit):
        self.prepare_thread.add(threading.current_thread().name)
        self.events.append(("prepare", unit))
        return f"p{unit}"

    def needs_model(self, unit, prepared):
        return unit % 2 == 1

    def settle(self, unit, prepared):
        self.settled.append(unit)

    def ask(self, unit, prepared, cancelled):
        self.events.append(("ask", unit))
        if self._ask:
            return self._ask(unit, cancelled)
        return f"a{unit}"

    def commit(self, unit, prepared, answer):
        self.events.append(("commit", unit))
        self.committed.append((unit, prepared, answer))

    def put_back(self, units):
        self.back = list(units) + self.back

    def end_turn(self, res):
        self.ended += 1

    def idle_reason(self):
        return "nothing waits"


def _turn(p, *, budget=lambda: True, question=lambda: False, stop=lambda: False, **kw):
    spent: list[tuple[float, int]] = []
    r = mp.run_turn(p, may_continue=budget, spent=lambda s, n: spent.append((s, n)), stop=stop,
                    question=question, **kw)
    return r, spent


def test_two_checks_a_unit_the_check_after_one_is_the_check_before_the_next():
    p = Fake([1, 3, 5])
    r, spent = _turn(p)
    assert r.asked == 3 and r.idle == "nothing waits"
    checks = [e for e in p.events if e[0] == "check"]
    assert checks == [("check", True), ("check", False), ("check", False), ("check", False)], \
        "1 + N checks for N units (R4): only the turn's first unit pays a check before"
    assert [u for u, _, _ in p.committed] == [1, 3, 5] and p.ended == 1
    assert [n for _, n in spent] == [1, 1, 1]


def test_the_next_unit_is_prepared_on_its_own_thread_while_this_one_is_asked():
    ready = threading.Event()
    overlapped = []

    class P(Fake):
        def prepare(self, unit):
            got = super().prepare(unit)
            if unit == 3:
                ready.set()
            return got

    def ask(unit, cancelled):
        if unit == 1:
            overlapped.append(ready.wait(5))   # N+1 is prepared while N is asked (R5)
        return "a"
    p = P([1, 3], ask=ask)
    _turn(p)
    assert overlapped == [True]
    assert p.prepare_thread and all(n.startswith("prepare-") for n in p.prepare_thread)


def test_a_check_that_moved_defers_and_writes_nothing_of_the_unit():
    p = Fake([1, 3], checks=["a", "a", "b"])
    r, _ = _turn(p)
    assert r.deferred and "moved" in r.deferred
    assert [u for u, _, _ in p.committed] == [1]
    assert p.back == [3], "the unit asked under a moved load is given again, never written"


def test_a_question_cancels_the_unit_in_flight_and_it_is_read_again():
    def ask(unit, cancelled):
        raise mp.Cancelled("a question")
    p = Fake([1, 3], ask=ask)
    r, _ = _turn(p)
    assert r.cancelled and p.committed == [] and p.back == [1, 3]


def test_a_question_between_units_stops_the_turn_before_the_next():
    asked = {"n": 0}

    def ask(unit, cancelled):
        asked["n"] += 1
        return "a"
    p = Fake([1, 3, 5], ask=ask)
    r, _ = _turn(p, question=lambda: asked["n"] >= 1)
    assert r.stood_aside and r.asked == 1 and p.back == [3] and p.todo == [5]


def test_the_stop_is_honoured_between_units():
    p = Fake([1, 3, 5])
    r, _ = _turn(p, stop=lambda: len(p.committed) >= 2)
    assert r.stopped and [u for u, _, _ in p.committed] == [1, 3] and p.back == [5]


def test_units_done_without_the_model_are_charged_but_teach_no_floor_and_are_bounded():
    p = Fake([2, 4, 6, 8, 10, 12])
    r, spent = _turn(p, cheap_quota=4)
    assert r.cheap == 4 and r.asked == 0 and p.settled == [2, 4, 6, 8]
    assert spent and all(n == 0 for _, n in spent), "a carried figure is time, never a floor sample"
    assert not any(e[0] == "check" for e in p.events), "no model call, no check"
    assert p.back == [10], "the unit prepared ahead is given again"


def test_nothing_left_is_idle():
    r, _ = _turn(Fake([]))
    assert r.idle == "nothing waits" and r.asked == r.cheap == 0


def test_the_budget_ends_the_turn_after_its_first_unit():
    p = Fake([1, 3, 5])
    r, _ = _turn(p, budget=lambda: False)
    assert r.asked == 1 and p.back == [3]


# --------------------------------------------------------------------------
# the model file and the resource

JSON_FILE = """# header comment
{
  "name": "louise-chat-qwen3.6-35b-a3b",
  "concurrency_groups": ["louise-large-chat"],
  "parameters": {"model": "Qwen3.6-35B-A3B-Q4_K_M.gguf", "seed": 0}
}
"""
YAML_FLOW = """name: louise-describe-qwen3.6-35b-a3b
backend: vega-louise-llama-cpp
concurrency_groups: [louise-large-chat]
mmproj: mmproj-F16.gguf
parameters:
  model: Qwen3.6-35B-A3B-Q4_K_M.gguf
  temperature: 0
"""
YAML_BLOCK = """name: x
concurrency_groups:
  - 'b-group'
  - a-group
parameters:
  seed: 1
  model: "w.gguf"  # the weights
"""


def test_the_model_file_s_weights_and_groups_are_read_from_json_or_yaml():
    assert mp.model_file_fields(JSON_FILE) == mp.ModelFile("Qwen3.6-35B-A3B-Q4_K_M.gguf",
                                                           ("louise-large-chat",))
    assert mp.model_file_fields(YAML_FLOW) == mp.ModelFile("Qwen3.6-35B-A3B-Q4_K_M.gguf",
                                                           ("louise-large-chat",))
    assert mp.model_file_fields(YAML_BLOCK) == mp.ModelFile("w.gguf", ("b-group", "a-group"))
    assert mp.model_file_fields("name: y\n") == mp.ModelFile(None, ())


def _served(files):
    def get(url, timeout):
        name = url.rsplit("/", 1)[1]
        return SimpleNamespace(status_code=200, json=lambda: {"config": files[name]})
    return get


def test_the_resource_is_the_card_s_group_else_the_model():
    mp.forget_model_files()
    get = _served({"describer": YAML_FLOW, "lone": "name: lone\n"})
    assert mp.resource_of("http://m/", "describer", get=get) == "group:louise-large-chat"
    assert mp.resource_of("http://m", "lone", get=get) == "model:http://m/lone"
    mp.forget_model_files()


def _pass(producers, *, question=lambda: False, clock=None, said=None):
    s = sched_mod.Scheduler(base_quantum_s=1.0)
    said = said if said is not None else []
    t = {"now": 0.0}
    p = mp.Pass(question=question, stop=lambda: False, say=lambda n, w: said.append((n, w)), sched=s,
                resolve=lambda prod: "group:louise-large-chat", clock=clock or (lambda: t["now"]))
    p.offer(producers)
    return p, s, said, t


def test_two_producers_on_one_group_are_two_flows_of_one_resource():
    a, b = Fake([1], name="a"), Fake([1], name="b")
    p, s, _, _ = _pass([a, b])
    assert p.round() and p.round()
    assert set(s.snapshot()["group:louise-large-chat"]) == {"a", "b"}
    assert a.committed and b.committed


def test_a_question_starts_no_turn():
    a = Fake([1])
    p, _s, said, _ = _pass([a], question=lambda: True)
    assert not p.round() and a.events == []
    assert said and "question" in said[-1][1]


def test_a_turn_is_a_unit_of_a_collection_the_node_runs_registered_then_asked():
    """The round offered a producer while the node ran its collection; a
    pause or a command's lock since left the pass only at the next offer,
    and the retirement waited for nothing of the pass's thread: a reading
    landed after the lock went (app/store/at_work.py `unit`, the worker's door)."""
    from contextlib import contextmanager
    runs, at = {"a"}, []

    @contextmanager
    def door(name):
        at.append(("in", name))
        try:
            yield name in runs
        finally:
            at.append(("out", name))
    a, b = Fake([1, 3], name="a"), Fake([1], name="b")
    p, _s, _said, _ = _pass([a, b])
    p.door, p.runs = door, lambda n: n in runs
    p.round(), p.round()
    assert [u for u, *_ in a.committed] == [1, 3] and b.events == [], "a turn into a collection the node let go"
    assert ("in", "b") in at and at.index(("in", "a")) < at.index(("out", "a"))
    # let go in the middle of its turn: the turn ends at its next unit
    c = Fake([1, 3, 5], name="c")
    runs.add("c")
    real = c.commit

    def commit(unit, prep, answer):
        real(unit, prep, answer)
        runs.discard("c")
    c.commit = commit
    p.offer([c])
    p.round()
    assert [u for u, *_ in c.committed] == [1], "the retirement is the turn's stop too"


def test_a_blocked_producer_is_said_and_released_idle():
    a = Fake([1], blocked="waits for query mode")
    p, s, said, _ = _pass([a])
    assert not p.round()
    assert said == [("met-described", "waits for query mode")]
    assert not s.snapshot()["group:louise-large-chat"]["met-described"]["in_rotation"]


def test_a_deferred_producer_waits_out_its_backoff_before_its_next_turn():
    a = Fake([1, 3], checks=["x", "y"])
    p, s, said, t = _pass([a])
    p.round()
    assert a.back == [1, 3] and "deferred" in said[-1][1]
    a.checks = []
    t["now"] = 30.0
    s._flows["group:louise-large-chat"]["met-described"].last_release = -1e9   # re-probed
    p.round()
    assert not a.committed, "not before the backoff"
    t["now"] = 61.0
    s._flows["group:louise-large-chat"]["met-described"].last_release = -1e9
    p.round()
    assert [u for u, _, _ in a.committed] == [1, 3]


def test_a_producer_no_longer_offered_leaves_the_scheduler():
    a = Fake([1])
    p, s, _, _ = _pass([a])
    p.round()
    p.offer([])
    p.round()
    assert s.snapshot().get("group:louise-large-chat", {}) == {}


def test_a_producer_that_fails_its_walk_still_ends_its_turn():
    """`end_turn` lets go of what `blocked` took (the read lock): it runs
    whatever fails."""
    class Broken(Fake):
        def next(self):
            raise OSError("the part is gone")
    p = Broken([1])
    try:
        _turn(p)
    except OSError:
        pass
    assert p.ended == 1


# --------------------------------------------------------------------------
# several units at once (`slots`; 2026-12-14, docs/notes/describer-slots.md)

def _slow_asks(n_slots):
    """An ask that waits until `n_slots` are in flight together (or 2 s), and
    records the most in flight at once."""
    lock = threading.Lock()
    state = {"now": 0, "most": 0}
    full = threading.Barrier(n_slots, timeout=2)

    def ask(unit, cancelled):
        with lock:
            state["now"] += 1
            state["most"] = max(state["most"], state["now"])
        try:
            full.wait()
        except threading.BrokenBarrierError:
            pass
        # later units answer FIRST: the commits must still come in order
        time.sleep(0.05 * (10 - unit % 10) / 10)
        with lock:
            state["now"] -= 1
        return f"a{unit}"
    return ask, state


def test_slots_ask_several_at_once_and_commit_in_the_order_given():
    ask, state = _slow_asks(3)
    p = Fake([1, 3, 5, 7, 9, 11], ask=ask)
    p.slots = 3
    r, spent = _turn(p)
    assert r.asked == 6 and state["most"] == 3, "three asked at once"
    assert [u for u, _, _ in p.committed] == [1, 3, 5, 7, 9, 11], "committed in next's order"
    assert len([e for e in p.events if e == ("check", False)]) == 6, "a check after each unit (R4)"


def test_a_unit_without_the_model_waits_for_those_in_flight():
    ask, _ = _slow_asks(2)
    p = Fake([1, 3, 4, 5], ask=ask)
    p.slots = 2
    _turn(p)
    order = [e for e in p.events if e[0] == "commit"]
    assert order == [("commit", 1), ("commit", 3), ("commit", 5)]
    assert p.settled == [4]


def test_a_deferral_writes_what_landed_before_it_and_gives_back_the_rest():
    ask, _ = _slow_asks(2)
    p = Fake([1, 3, 5, 7], ask=ask, checks=["t", "t", "moved", "moved", "moved"])
    p.slots = 2
    r, _ = _turn(p)
    assert r.deferred and [u for u, _, _ in p.committed] == [1]
    assert p.back[:2] == [3, 5], "the units not written are given again first, in order"


def test_a_stop_lets_the_asks_in_flight_land():
    ask, _ = _slow_asks(2)
    stopped = {"n": 0}

    def stop():
        stopped["n"] += 1
        return stopped["n"] > 2
    p = Fake([1, 3, 5, 7], ask=ask)
    p.slots = 2
    r, _ = _turn(p, stop=stop)
    assert r.stopped and [u for u, _, _ in p.committed] == [1, 3]
