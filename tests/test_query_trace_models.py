"""THE EVIDENCE FOR PAGED AGAINST PARKED, PER MODEL (operator, 2026-12-10,
through München: "For moe model paging might be preferable, however it's your
call, do some logging of only augusto and admin to collect some evidence and
decide in some days"): an admin's question line carries `models_used`, one
entry per model it asked — the state the model was met in (resident, paged,
parked, cold), how it got there, the time to its first useful output and the
bytes its process took back on the card (app/ask/query_trace.py). From model_load's
cache and the trace's own samples: no request of its own, nothing for anyone
but an admin."""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app.ask import cancel, query_trace
from app.store import config
from app.engines import model_load, model_use

URL = "http://localai:8080"
GIB = 1 << 30


@pytest.fixture
def traced(tmp_path, monkeypatch):
    """A trace whose sampler reads the card only when the question ends (the
    'after' reading); the test puts the 'before' reading in itself."""
    monkeypatch.setattr(query_trace, "trace_dir", lambda: tmp_path)
    monkeypatch.setattr(query_trace, "FIRST_S", 30.0)
    monkeypatch.setattr(query_trace, "_models", lambda *a: {})
    monkeypatch.setattr(query_trace, "_collections", list)
    monkeypatch.setattr(model_load, "_anchor", {})
    monkeypatch.setattr(model_load, "cached_models", lambda server: (frozenset({"bge", "chat"}), 2.0))
    monkeypatch.setattr(model_load, "parked", lambda server: {})
    monkeypatch.setattr(query_trace, "_rest_of", lambda server, model: None)    # at rest: not known
    return tmp_path


def _card(*procs: dict) -> list[dict]:
    return [{"card": "card0", "vram_used": 0, "processes": list(procs)}]


def _proc(pid: int, vram: int, host: int, ancestors=()) -> dict:
    return {"label": "ld.so", "vram": vram, "host": host, "ns_pid": pid, "ns_ancestors": list(ancestors)}


def _line(d: Path, trace: query_trace.Trace) -> dict:
    trace.join(10)
    lines = [json.loads(x) for f in sorted(d.glob("*.jsonl")) for x in f.read_text().splitlines()]
    assert len(lines) == 1
    return lines[0]


def _use(line: dict, model: str) -> dict:
    return next(u for u in line["models_used"] if u["model"] == model)


def test_a_paged_encoder_is_met_paged_and_its_bytes_come_back(traced, monkeypatch):
    model_load._anchor[(URL, "bge")] = (4242, 1, 0.0, 0.0)
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card(_proc(4242, 2 * GIB, 0)))     # after: on the card
    t = query_trace.start("search", "j1", "admin:augusto", "q")
    t._procs.append((0.0, [_proc(4242, GIB // 2, 3 * GIB // 2)]))                         # before: paged out
    with query_trace.current(t):
        query_trace.asking(f"{URL}/v1/embeddings", "bge")
        query_trace.asking(URL, "bge")                       # a second ask keeps the first
        query_trace.answered(URL, "bge")
        query_trace.answered(URL, "bge")                     # and the first answer
    t.end()
    u = _use(_line(traced, t), "bge")
    assert u["server"] == URL and u["state"] == "paged" and u["how"] == "paged by the driver"
    assert u["host_bytes_before"] == 3 * GIB // 2 and u["card_bytes_after"] == 2 * GIB
    assert u["moved_back_bytes"] == 2 * GIB - GIB // 2
    assert u["first_output_ms"] == pytest.approx(u["answered_ms"] - u["asked_ms"], abs=0.11)
    assert u["cache_age_s"] == 2.0


def test_a_resident_model_and_one_behind_a_wrapper(traced, monkeypatch):
    """LocalAI's pid may be the VeGa wrapper's: the engine below it is placed
    by its ancestors (the panel's own rule, gpu_models.process_name)."""
    model_load._anchor[(URL, "bge")] = (100, 1, 0.0, 0.0)
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card(_proc(101, GIB, 0, ancestors=(100,))))
    t = query_trace.start("search", "j2", "admin:augusto", "q")
    t._procs.append((0.0, [_proc(101, GIB, 0, ancestors=(100,))]))
    with query_trace.current(t):
        query_trace.asking(URL, "bge")
        query_trace.answered(URL, "bge")
    t.end()
    u = _use(_line(traced, t), "bge")
    assert u["state"] == "resident" and u["how"] is None and u["moved_back_bytes"] == 0


MB = 1_000_000


@pytest.mark.parametrize(("card", "host", "rest", "state"), [
    # the 9B chat as München read it before each of three answers, 2026-12-11:
    # 680.9 MB in host memory by design, nothing missing from the card
    (9_993_637_888, 680_935_424, 9_993_637_888, "resident"),
    (9_993_637_888, 680_935_424, None, "resident"),        # at rest unknown: less on the host than on the card
    (9_993_637_888 - 300 * MB, 980 * MB, 9_993_637_888, "paged"),   # 300 MB of it gone from the card
    (9_993_637_888 - 200 * MB, 880 * MB, 9_993_637_888, "resident"),  # under the floor: not said
    (GIB // 2, 3 * GIB // 2, None, "paged"),                # at rest unknown: more on the host than on the card
    (100 * MB, 200 * MB, 300 * MB, "paged"),                # a small model: half of it gone
])
def test_paged_is_what_is_missing_from_the_card_never_the_host_buffers_by_design(traced, monkeypatch,
                                                                                    card, host, rest, state):
    model_load._anchor[(URL, "chat")] = (7, 1, 0.0, 0.0)
    monkeypatch.setattr(query_trace, "_rest_of", lambda server, model: rest if model == "chat" else None)
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card(_proc(7, card, host)))
    t = query_trace.start("answer", "jr", "admin:augusto", "q")
    t._procs.append((0.0, [_proc(7, card, host)]))
    with query_trace.current(t):
        query_trace.asking(URL, "chat")
        query_trace.answered(URL, "chat")
    t.end()
    u = _use(_line(traced, t), "chat")
    assert u["state"] == state and u["rest_bytes"] == rest
    assert u["how"] == ("paged by the driver" if state == "paged" else None)


def test_a_cold_model_says_what_stopped_it_and_counts_its_whole_load(traced, monkeypatch):
    monkeypatch.setattr(model_load, "cached_models", lambda server: (frozenset(), 0.5))
    monkeypatch.setattr(query_trace, "_last_event_of",
                        lambda model, before, col: ["2026-12-10T15:20:00.000+00:00", "info", f"evicted {model}"])
    t = query_trace.start("search", "j3", "admin:augusto", "q")
    t._events_of = object()                                  # the node has a log to read events from
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card(_proc(7, 3 * GIB, 0)))
    t._procs.append((0.0, []))
    with query_trace.current(t):
        query_trace.asking(URL, "rerank")
        model_load._anchor[(URL, "rerank")] = (7, 1, 0.0, 0.0)     # its process exists once loaded
        query_trace.answered(URL, "rerank")
    t.end()
    u = _use(_line(traced, t), "rerank")
    assert u["state"] == "cold" and u["how"][2] == "evicted rerank"
    assert u["moved_back_bytes"] == 3 * GIB and "card_bytes_before" not in u


def test_a_parked_model_says_parked_and_its_size(traced, monkeypatch):
    monkeypatch.setattr(model_load, "parked", lambda server: {"stt": (1_480_186_624, 0)})
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card())
    t = query_trace.start("heard", "j4", "admin:augusto", "")
    with query_trace.current(t):
        query_trace.asking(URL, "stt")
        query_trace.answered(URL, "stt")
    t.end()
    u = _use(_line(traced, t), "stt")
    assert u["state"] == "parked" and u["how"] == "parked" and u["parked_bytes"] == 1_480_186_624


def test_the_chat_model_s_first_output_is_its_first_word(traced, monkeypatch):
    monkeypatch.setattr(config, "CHAT_MODEL", "chat")
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card())
    t = query_trace.start("answer", "j5", "admin:augusto", "q")
    with query_trace.current(t):
        query_trace.asking(URL, "chat")
        query_trace.answered(URL, "chat")                    # the stream's headers
        t.marks.append(["first_word", t._uses[(URL, "chat")]["asked"] + 250.0])
    t.end()
    u = _use(_line(traced, t), "chat")
    assert u["first_output_ms"] == pytest.approx(250.0)


def test_nothing_is_noted_without_an_admin_s_question(traced):
    assert query_trace.now() is None
    query_trace.asking(URL, "bge")                           # no trace: nothing, no error
    query_trace.answered(URL, "bge")
    assert query_trace.start("search", "j", "user:bob", "q") is None
    assert query_trace.within(None, lambda: query_trace.now()) is None


def test_a_broken_trace_never_raises_into_the_question():
    class Broken:
        def model_asked(self, *a):
            raise RuntimeError("x")

        def model_answered(self, *a):
            raise RuntimeError("x")
    with query_trace.current(Broken()):                      # type: ignore[arg-type]
        query_trace.asking(URL, "bge")
        query_trace.answered(URL, "bge")


def test_a_pool_thread_works_for_the_question_that_started_it(traced, monkeypatch):
    """A federated search's legs run in a pool (cancel.carry): their encoders
    are noted in the question's line."""
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card())
    t = query_trace.start("search", "j6", "admin:augusto", "q")
    with query_trace.current(t), ThreadPoolExecutor(2) as ex:
        list(ex.map(cancel.carry(lambda m: query_trace.asking(URL, m)), ["bge", "nemo"]))
    other = threading.Thread(target=lambda: query_trace.asking(URL, "stray"))   # not carried: not noted
    other.start()
    other.join()
    t.end()
    assert {u["model"] for u in _line(traced, t)["models_used"]} == {"bge", "nemo"}


def test_a_real_use_is_the_answer(traced, monkeypatch):
    """model_use.touch, which every role calls after a real answer, is the
    answer's time; a check's request (not_work) is none."""
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card())
    t = query_trace.start("search", "j7", "admin:augusto", "q")
    with query_trace.current(t):
        with model_use.not_work():
            model_use.touch(URL, "gate")
        model_use.touch(f"{URL}/v1/rerank", "rerank")
    t.end()
    used = {u["model"]: u for u in _line(traced, t)["models_used"]}
    assert "gate" not in used and used["rerank"]["answered_ms"] is not None
    assert used["rerank"]["asked_ms"] is None and used["rerank"]["first_output_ms"] is None


def test_each_room_a_load_meets_is_noted_with_the_host_beside_it(traced, monkeypatch):
    """The room's decision before a question's load (model_evict.before_load):
    the outcome's own fields, deferred or not, the seconds it took and the
    host's MemAvailable — whatever fields the outcome grows, they come along."""
    from app.engines import model_evict
    monkeypatch.setattr(query_trace, "_gpus", lambda: _card())
    monkeypatch.setattr(query_trace, "_meminfo", lambda: {"MemAvailable": 17_088 << 20})
    t = query_trace.start("search", "j8", "admin:augusto", "q")
    with query_trace.current(t):
        query_trace.room(URL, "qwen3-4b", model_evict.Outcome(False, need=3 * GIB, free=GIB, why="host short",
                                                             host="17,088 MiB available"), 30.2)
        query_trace.room(URL, "rerank", None, 0.001)
    query_trace.room(URL, "stray", None, 0.0)                # no question: nothing
    t.end()
    rooms = _line(traced, t)["room_decisions"]
    assert [r["model"] for r in rooms] == ["qwen3-4b", "rerank"]
    assert rooms[0]["outcome"]["deferred"] is True and rooms[0]["outcome"]["host"] == "17,088 MiB available"
    assert rooms[0]["waited_s"] == 30.2 and rooms[0]["mem_available"] == 17_088 << 20
    assert rooms[1]["outcome"] is None


def test_the_rest_is_the_one_the_eviction_judges_against(monkeypatch):
    """`_rest_of` is `resident.rest_known` over the keeper's memory: the same
    figure `model_evict.host_leftovers` judges "in host memory" against."""
    from app.engines import resident
    seen = []
    monkeypatch.setattr(resident, "_memory_now", lambda: "mem")
    monkeypatch.setattr(resident, "rest_known",
                        lambda server, model, mem: seen.append((server, model, mem)) or 123)
    assert query_trace._rest_of(URL, "chat") == 123
    assert seen == [(URL, "chat", "mem")]
