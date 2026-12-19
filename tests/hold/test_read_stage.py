"""THE READ STAGE (app/hold/read_stage.py; docs/notes/step-read-stage.md): a
step-sister's figures read by the worker, a figure at a time, from a cursor,
under the mode rule, the gate and the two checks. Source, model server and
VeGa faked; the figures containers and the reading files real."""
from __future__ import annotations

import hashlib
import time
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.hold import codex as cx
from app.hold import describer as dsc
from app.hold import figures as figs_mod
from app.hold import model_pass, read_run, read_set, read_stage, seed
from app.hold import runs as runs_mod
from app.hold import shard as shard_mod
from app.pack import records
from app.plugins.step import source as step_source
from tests.hold.test_codex_step import _step
from tests.hold.test_read_run import _jpeg, _load, sse_stream

NAME = "met-described"
DESCRIBER = (b"name: describer\nconcurrency_groups: [louise-large-chat]\n"
             b"parameters:\n  model: Qwen3.6-35B-A3B-Q4_K_M.gguf\n")
CONFIG = "sha256:" + hashlib.sha256(DESCRIBER).hexdigest()
FILES = {
    "describer": DESCRIBER.decode(),
    "chat-35b": "name: chat-35b\nparameters:\n  model: Qwen3.6-35B-A3B-Q4_K_M.gguf\n",
    "chat-qwen4": "name: chat-qwen4\nparameters:\n  model: Qwen4-35B-A3B-Q4_K_M.gguf\n",
    "chat-9b": "name: chat-9b\nparameters:\n  model: Qwen3.5-9B-Q4_K_M.gguf\n",
}
RUN = "sha256:" + "5" * 64


@pytest.fixture(autouse=True)
def _fresh_files():
    model_pass.forget_model_files()
    yield
    model_pass.forget_model_files()


class Source:
    """Her source's SHARD: parts of records with real figures containers."""

    def __init__(self, d: Path):
        self.d = d
        self.parts: dict[int, list[dict]] = {}
        self.read_records = 0

    def put(self, n: int, recs: list[tuple[str, list[bytes]]], *, held: bool = True) -> list[dict]:
        out = [{"uid": uid, "content_hash": "e" * 32,
                "figures": [{"hash": "sha256:" + hashlib.sha256(b).hexdigest(), "seq": i, "carried": True}
                            for i, b in enumerate(figs)]} for uid, figs in recs]
        self.parts[n] = out
        if held:
            self.hold(n, [b for _, figs in recs for b in figs])
        return out

    def hold(self, n: int, figs: list[bytes]) -> None:
        p = self.d / shard_mod.figures_path("all", n)
        p.parent.mkdir(parents=True, exist_ok=True)
        figs_mod.write_container(p, {hashlib.sha256(b).hexdigest(): b for b in figs})

    def records(self, path):
        n = int(Path(path).name.split(".")[0])
        for r in self.parts[n]:
            self.read_records += 1
            yield r


@pytest.fixture
def stage(monkeypatch, tmp_path):
    codex = cx.from_dict(_step(set=read_set.set_id(), config=CONFIG,
                               input={"max_side": 64, "format": "png",
                                      "resizer": dsc.resizer_name()}))
    src = Source(tmp_path / "met-shard")
    st = {"codex": codex, "snapshots": ["2026-12"], "mode": "query",
          "chats": {"query": "chat-35b", "embed": "chat-9b", "custom": ""},
          "run": RUN, "files": dict(FILES), "text": lambda body: "A described figure.",
          "streamed": [], "src": src, "root": tmp_path / "root", "corpus": tmp_path / "corpus",
          "warms": 0, "loads_asked": 0, "down": None}
    monkeypatch.setattr(read_run.col, "read", lambda root, name: codex if name == NAME
                        else SimpleNamespace(plugin=None))
    monkeypatch.setattr(read_run.col, "name_of", lambda root, cid: "met")
    monkeypatch.setattr(read_run.col, "shard_dir_of", lambda root, name: src.d)
    monkeypatch.setattr(seed, "snapshot_ids", lambda root, name: list(st["snapshots"]))
    monkeypatch.setattr(seed, "latest_snapshot", lambda root, name, snap=None: SimpleNamespace(
        shards=[SimpleNamespace(slice="all", n=n, path=f"shards/all/{n:05d}.jsonl.zst")
                for n in sorted(src.parts)]))
    monkeypatch.setattr(records, "iter_records", src.records)

    def get(url, timeout=None, params=None):
        if url.endswith("/vega/loads"):
            st["loads_asked"] += 1
            if st.get("unloaded"):
                st["unloaded"] = False      # woken by `load_in_force`: told from then on
                return SimpleNamespace(status_code=404, json=lambda: {})
            return SimpleNamespace(status_code=200, json=lambda: {"run_id": st["run"]})
        name = url.rsplit("/", 1)[1]
        return SimpleNamespace(status_code=200, json=lambda: {"config": st["files"][name]})

    def load_in_force(server, model, vega_url, *, get=None, post=None, warm_up=True):
        st["warms"] += 1
        return _load(codex, st["run"])
    monkeypatch.setattr(read_run.step_create, "load_in_force", load_in_force)
    monkeypatch.setattr(runs_mod, "describe", lambda server, rid, **k: _load(codex, rid))

    def post(url, json, timeout):
        return SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {
            "content": st["text"](json)}}]})

    def text(body):
        st["streamed"].append(body)
        return st["text"](body)
    st.update(get=get, post=post, stream=sse_stream(text))
    return st


def _gate(st):
    g = read_run.gate(st["root"], NAME, server="http://m", model="describer", vega_url="http://v",
                      get=st["get"], post=st["post"], reload=lambda: None, stream=st["stream"])
    st["streamed"].clear()
    return g


def _producer(st, **kw):
    logs: list[tuple[str, str]] = []
    p = read_stage.ReadProducer(
        st["root"], NAME, corpus_root=st["corpus"], server="http://m", model="describer",
        vega_url="http://v", mode_chat=lambda: (st["mode"], st["chats"]),
        stands_down=lambda: st["down"], log=lambda lvl, msg: logs.append((lvl, msg)),
        get=st["get"], post=st["post"], stream=st["stream"], **kw)
    p.logs = logs
    return p


def _turn(p, *, budget=None, question=lambda: False):
    """The pass's round, without the scheduler: blocked, then one turn."""
    why = p.blocked()
    if why:
        return why
    n = {"u": 0}

    def may_continue():
        n["u"] += 1
        return budget is None or n["u"] < budget
    return model_pass.run_turn(p, may_continue=may_continue, spent=lambda s, u: None,
                               stop=lambda: False, question=question)


def _readings(st) -> list[Path]:
    return sorted((st["corpus"] / step_source.READINGS).glob("*/*.json"))


def _figs(n, base=0):
    return [_jpeg((base + i) * 20 % 250) for i in range(n)]


# --------------------------------------------------------------------------


def test_the_stage_reads_every_figure_once_and_opens_the_completeness_gate(stage):
    f = _figs(5)
    stage["src"].put(1, [("met:1", f[:2]), ("met:2", f[2:3])])
    stage["src"].put(2, [("met:3", f[3:5])])
    _gate(stage)
    p = _producer(stage)
    r = _turn(p)
    assert r.asked == 5 and len(_readings(stage)) == 5
    # the next turn finds the end once nothing is in hand: whole, pruned, the gate open
    r2 = _turn(p)
    assert r2.asked == 0 and r2.idle == "read met 2026-12 whole"
    assert _turn(p) == "read met 2026-12 whole: waits for her source's next snapshot"
    ok, says = read_run.ready_to_snapshot(stage["root"], NAME)
    assert ok, says
    prog = read_run.progress(stage["root"], NAME)
    assert prog["complete"] and prog["by"] == "stage" and prog["written"] == 5


def test_each_reading_written_tells_the_worker_it_landed(stage):
    """Her card follows her readings (operator, 2026-12-14): every written
    reading calls `landed`, so the worker owes her a scan."""
    f = _figs(3)
    stage["src"].put(1, [("met:1", f[:2]), ("met:2", f[2:3])])
    _gate(stage)
    told: list[int] = []
    p = _producer(stage, landed=lambda: told.append(1))
    _turn(p)
    assert len(_readings(stage)) == 3 and len(told) == 3


def test_a_turn_costs_its_figures_never_the_corpus_resuming_from_the_cursor(stage):
    f = _figs(6)
    stage["src"].put(1, [(f"met:{i}", [f[i]]) for i in range(6)])
    _gate(stage)
    p = _producer(stage)
    r = _turn(p, budget=2)
    assert r.asked == 2
    cursor = read_run.progress(stage["root"], NAME)["cursor"]
    assert cursor == {"part": ["all", 1], "uid": "met:1", "figure": hashlib.sha256(f[1]).hexdigest()}
    # a restart: a new producer resumes after the cursor, reading no figure twice
    stage["streamed"].clear()
    q = _producer(stage)
    r = _turn(q)
    assert r.asked == 4 and len(stage["streamed"]) == 4 and len(_readings(stage)) == 6


def test_two_checks_a_reading_and_the_load_is_asked_without_waking_after_the_first(stage):
    stage["src"].put(1, [(f"met:{i}", [b]) for i, b in enumerate(_figs(3))])
    _gate(stage)
    stage["warms"] = 0
    p = _producer(stage)
    _turn(p)
    assert stage["warms"] == 1, "the turn's first check may wake the describer; no other"
    # 1 + 3: `blocked` asks which load her gate must have passed on, then
    # each reading's check after
    assert stage["loads_asked"] == 4, "the gate's look and each reading's check read /vega/loads, never warm"


def test_a_figure_held_is_carried_and_not_asked(stage):
    f = _figs(3)
    stage["src"].put(1, [(f"met:{i}", [b]) for i, b in enumerate(f)])
    _gate(stage)
    _turn(_producer(stage))
    # her source's next snapshot: the same figures, the records changed
    stage["snapshots"].append("2027-01")
    for r in stage["src"].parts[1]:
        r["content_hash"] = "f" * 32
    stage["streamed"].clear()
    p = _producer(stage)
    r = _turn(p)
    assert r.asked == 0 and r.cheap == 3 and stage["streamed"] == []
    prog = read_run.progress(stage["root"], NAME)
    assert prog["snapshot"] == "2027-01" and prog["carried"] == 3
    body = json.loads(_readings(stage)[0].read_text())
    assert body["source"]["content_hash"] == "f" * 32 and body["source"]["snapshot"] == "2027-01"


def test_a_figure_her_source_does_not_hold_yet_waits_and_is_read_when_its_container_moves(stage):
    f = _figs(3)
    stage["src"].put(1, [("met:1", [f[0]])])
    stage["src"].put(2, [("met:2", [f[1], f[2]])], held=False)
    _gate(stage)
    p = _producer(stage)
    r = _turn(p)
    assert r.asked == 1 and r.idle and "waits for 2 figures" in r.idle
    ok, says = read_run.ready_to_snapshot(stage["root"], NAME)
    assert not ok and "her read stage" in says and "waits for 2 figures" in says
    # nothing moved: no re-walk, no read
    before = stage["src"].read_records
    r = _turn(p)
    assert r.asked == 0 and stage["src"].read_records == before
    stage["src"].hold(2, [f[1], f[2]])
    r = _turn(p)
    assert r.asked == 2 and stage["src"].read_records == before, "the waiting list, never the walk"
    assert len(_readings(stage)) == 3
    assert _turn(p).idle == "read met 2026-12 whole"
    assert read_run.ready_to_snapshot(stage["root"], NAME)[0]


def test_the_waiting_list_is_bounded_and_a_pass_past_it_is_never_whole(stage, monkeypatch):
    monkeypatch.setattr(read_stage, "WAITING_KEEP", 2)
    f = _figs(4)
    stage["src"].put(1, [(f"met:{i}", [b]) for i, b in enumerate(f)], held=False)
    _gate(stage)
    p = _producer(stage)
    r = _turn(p)
    assert r.asked == 0 and "2 more past the list's bound" in r.idle
    stage["src"].hold(1, f)
    r = _turn(p)
    assert r.asked == 2
    r = _turn(p)
    assert "past the waiting list's bound" in r.idle and "cannot be whole" in r.idle
    assert not read_run.ready_to_snapshot(stage["root"], NAME)[0]


def test_a_cut_reading_is_a_fault_and_the_rest_are_read(stage):
    import contextlib

    from tests.hold.test_read_run import SSE
    f = _figs(2)
    stage["src"].put(1, [("met:1", [f[0]]), ("met:2", [f[1]])])
    _gate(stage)
    n = {"i": 0}

    @contextlib.contextmanager
    def stream(url, body, timeout):
        n["i"] += 1
        yield SSE("half", finish="length") if n["i"] == 1 else SSE("whole")
    p = _producer(stage)
    p.stream = stream
    r = _turn(p)
    assert r.asked == 2 and len(_readings(stage)) == 1
    [err] = dsc.read_errors(read_run.errors_path(stage["root"], NAME)).values()
    assert err["source"] == "met:1" and "max_tokens" in err["error"]
    assert err["fragment"]["chars"] == 4 and not err["fragment"]["looping"]   # what was cut, kept
    assert err["run_id"].startswith("sha256:")                     # and the run that cut it


def test_a_cut_stands_under_its_own_run_and_is_read_again_under_another(stage):
    """2026-12-17: 3 of 5 cut figures read whole once the engine moved; a cut
    is a fact about the bytes AND the run (describer.stands)."""
    import hashlib
    f = _figs(3)
    stage["src"].put(1, [("met:1", [f[0]]), ("met:2", [f[1]]), ("met:3", [f[2]])])
    g = _gate(stage)
    cut = "the reading stopped at the method's max_tokens (2048): a fragment, not written"
    key = lambda uid, b: step_source.origin(uid, hashlib.sha256(b).hexdigest())   # noqa: E731
    dsc.record_errors(read_run.errors_path(stage["root"], NAME), {
        key("met:1", f[0]): {"source": "met:1", "error": cut, "run_id": g["run_id"]},
        key("met:2", f[1]): {"source": "met:2", "error": cut, "run_id": "sha256:" + "0" * 64},
        key("met:3", f[2]): {"source": "met:3", "error": cut}})          # recorded before runs were
    r = _turn(_producer(stage))
    assert r.asked == 2 and len(_readings(stage)) == 2               # met:2 and met:3 read again
    left = dsc.read_errors(read_run.errors_path(stage["root"], NAME))
    assert [v["source"] for v in left.values()] == ["met:1"]        # its own run's cut stands


def test_an_undecodable_figure_is_a_fault_without_asking_the_model(stage):
    bad = b"not an image at all"
    stage["src"].put(1, [("met:1", [bad]), ("met:2", [_jpeg(9)])])
    _gate(stage)
    r = _turn(_producer(stage))
    assert r.asked == 1 and r.cheap == 1 and len(stage["streamed"]) == 1
    assert "does not decode" in next(iter(dsc.read_errors(
        read_run.errors_path(stage["root"], NAME)).values()))["error"]


# -------------------------------------------------------------- the mode rule

def test_the_mode_rule_reads_only_where_the_mode_s_chat_shares_the_describer_s_weights(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    stage["mode"] = "custom"
    stage["chats"]["custom"] = "chat-9b"
    why = _turn(_producer(stage))
    assert why.startswith("waits for query mode") and "chat-9b" in why
    # EMBED MODE READS TOO (the operator, 2026-12-14), and indexes what she reads
    stage["mode"] = "embed"
    assert _turn(_producer(stage)).asked == 1
    stage["chats"]["query"] = "chat-qwen4"
    why = _turn(_producer(stage))
    assert "not the chat model of any mode" in why and "query: chat-qwen4" in why
    assert read_run.progress(stage["root"], NAME)["why"] == why, "the reason reaches woken.json"
    stage["chats"]["query"] = "chat-35b"
    stage["mode"] = "query"
    p = _producer(stage)
    assert p._mode_rule() is None


def test_no_passing_streamed_gate_the_stage_runs_it_itself_then_reads(stage):
    """RULE 2 (louvre-described, 2026-12-13: days waiting on a `--gate` nobody
    typed): the node runs her gate itself, then reads; an unstreamed gate is
    run again, streamed."""
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    p = _producer(stage, reload=lambda: None)
    assert _turn(p).asked == 1
    g = read_run.gate_record(stage["root"], NAME)
    assert g["passed"] and g["stream"] is True and g["run_id"] == RUN
    assert any("read gate PASSED" in m for _, m in p.logs)
    body = json.loads(read_run._gate_path(stage["root"], NAME).read_text())
    body["stream"] = False
    read_run._gate_path(stage["root"], NAME).write_text(json.dumps(body))
    p = _producer(stage, reload=lambda: None)
    assert p.blocked() is None and read_run.gate_record(stage["root"], NAME)["stream"] is True
    p.end_turn(model_pass.TurnResult())


def test_her_gate_is_given_up_for_a_question_and_nothing_is_recorded(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    p = _producer(stage, reload=lambda: None, question=lambda: True)
    why = p.blocked()
    assert why.startswith("stands aside: her read gate was given up")
    assert read_run.gate_record(stage["root"], NAME) is None


def test_a_gate_failed_on_this_load_and_file_is_not_run_again(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    body = json.loads(read_run._gate_path(stage["root"], NAME).read_text())
    body["passed"] = False
    read_run._gate_path(stage["root"], NAME).write_text(json.dumps(body))
    ran = []
    p = _producer(stage, reload=lambda: ran.append(1))
    assert "read gate FAILED" in p.blocked() and not ran


def test_a_sister_s_passing_gate_on_the_identical_method_is_adopted(stage):
    """RULE 1: the gate measures the describer, never the collection."""
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    sister = read_run._gate_path(stage["root"], "louvre-described")
    sister.parent.mkdir(parents=True)
    read_run._gate_path(stage["root"], NAME).rename(sister)
    codex = stage["codex"]
    import app.hold.read_run as rr
    real = rr.col.read
    rr.col.read = lambda root, name: codex if name in (NAME, "louvre-described") else real(root, name)
    try:
        ran = []
        p = _producer(stage, reload=lambda: ran.append(1))
        assert p.blocked() is None and not ran
        assert read_run.gate_record(stage["root"], NAME)["adopted_from"] == "louvre-described"
        p.end_turn(model_pass.TurnResult())
    finally:
        rr.col.read = real


def test_a_load_other_than_the_gate_s_is_gated_again_before_any_reading(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    stage["run"] = "sha256:" + "7" * 64
    reloads = []
    r = _turn(_producer(stage, reload=lambda: reloads.append(1)))
    assert reloads, "the new load is gated first"
    assert read_run.gate_record(stage["root"], NAME)["run_id"] == stage["run"]
    assert r.asked == 1 and len(_readings(stage)) == 1


def test_a_load_other_than_the_gate_s_at_the_check_defers_and_writes_nothing(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    p = _producer(stage)
    assert p.blocked() is None
    stage["run"] = "sha256:" + "7" * 64
    r = model_pass.run_turn(p, may_continue=lambda: True, spent=lambda s, n: None,
                            stop=lambda: False, question=lambda: False)
    p.end_turn(r)
    assert r.deferred and "not the one her gate passed on" in r.deferred
    assert _readings(stage) == [] and stage["streamed"] == []


def test_a_load_that_moves_during_a_reading_writes_nothing_of_it(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)]), ("met:2", [_jpeg(5)])])
    _gate(stage)

    def text(body):
        stage["run"] = "sha256:" + "8" * 64
        return "read under a load that moved"
    stage["text"] = text
    r = _turn(_producer(stage))
    assert r.deferred and _readings(stage) == []
    assert read_run.progress(stage["root"], NAME)["cursor"] is None


def test_a_question_cancels_the_reading_and_it_is_read_after(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    p = _producer(stage)
    r = _turn(p, question=lambda: True)
    assert r.stood_aside and _readings(stage) == []
    assert _turn(p).asked == 1


def test_a_hand_read_and_the_stage_never_read_at_once(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    with read_run.read_lock(stage["root"], NAME):
        why = _turn(_producer(stage))
    assert "another reader holds" in why
    assert _turn(_producer(stage)).asked == 1


def test_the_lock_is_let_go_at_the_turn_s_end(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    _turn(_producer(stage))
    with read_run.read_lock(stage["root"], NAME):
        pass


def test_a_stand_down_is_said(stage):
    stage["down"] = "the node is paused"
    assert _turn(_producer(stage)) == "the node is paused"


def test_the_pass_is_never_whole_while_its_last_figure_may_yet_defer(stage):
    """The walk's end is met by the figure prepared ahead while the last one
    is asked: a deferral of that one must leave the pass unfinished."""
    stage["src"].put(1, [("met:1", [_jpeg(3)]), ("met:2", [_jpeg(5)])])
    _gate(stage)
    n = {"i": 0}

    def text(body):
        n["i"] += 1
        if n["i"] == 2:
            stage["run"] = "sha256:" + "8" * 64          # met:2's load moves
        return "a figure"
    stage["text"] = text
    p = _producer(stage)
    r = _turn(p)
    assert r.asked == 1 and r.deferred
    prog = read_run.progress(stage["root"], NAME)
    assert not prog["complete"] and not read_run.ready_to_snapshot(stage["root"], NAME)[0]
    stage["run"] = RUN
    r = _turn(p)
    assert r.asked == 1 and len(_readings(stage)) == 2


def test_a_unit_whose_preparation_fails_is_given_back():
    from tests.hold.test_model_pass import Fake

    class P(Fake):
        def prepare(self, unit):
            if unit == 3:
                raise OSError("the container moved under the read")
            return super().prepare(unit)
    p = P([1, 3])
    with pytest.raises(OSError):
        model_pass.run_turn(p, may_continue=lambda: True, spent=lambda s, n: None,
                            stop=lambda: False, question=lambda: False)
    assert p.back == [3] and [u for u, _, _ in p.committed] == [1]


def test_a_reading_that_disagrees_with_its_record_is_corrected_in_the_same_unit(stage, monkeypatch):
    """Operator, 2026-12-06, "B": the correction asked in the reading's own
    exchange, streamed and cancellable as the read; the reading file keeps
    the first text; a reading that agrees asks once."""
    from tests.hold.test_codex_step import _check
    checked = cx.from_dict(_step(set=read_set.set_id(), config=CONFIG,
                                 input={"max_side": 64, "format": "png", "resizer": dsc.resizer_name()},
                                 check=_check()))
    monkeypatch.setattr(read_run.col, "read", lambda root, name: checked if name == NAME
                        else SimpleNamespace(plugin=None))
    f = _figs(2)
    recs = stage["src"].put(1, [("met:1", [f[0]]), ("met:2", [f[1]])])
    for r in recs:
        r["creators"] = ["Jean-Baptiste Carpeaux"]
        r["extra"] = {"artistDisplayName": "Jean-Baptiste Carpeaux", "objectBeginDate": 1865,
                      "objectEndDate": 1867}
    _gate(stage)

    def text(body):
        msgs = body["messages"]
        if len(msgs) == 3:
            return "A marble group. It bears a signature."
        image = msgs[0]["content"][1]["image_url"]["url"]
        return ('A marble group. It is signed "A. Cain".' if image == first_image["url"]
                else "A marble group.")
    first_image = {}

    def text_first(body):
        first_image.setdefault("url", body["messages"][0]["content"][1]["image_url"]["url"])
        return text(body)
    stage["text"] = text_first
    p = _producer(stage)
    r = _turn(p)
    assert r.asked == 2
    bodies = stage["streamed"]
    assert len(bodies) == 3 and len(bodies[1]["messages"]) == 3
    assert bodies[1]["messages"][1] == {"role": "assistant", "content": 'A marble group. It is signed "A. Cain".'}
    files = [json.loads(x.read_bytes()) for x in _readings(stage)]
    got = {fl["source"]["uid"]: fl for fl in files}
    assert got["met:1"]["text"] == "A marble group. It bears a signature."
    assert got["met:1"]["check"]["read"] == 'A marble group. It is signed "A. Cain".'
    assert got["met:2"]["check"] is None and got["met:2"]["text"] == "A marble group."
    assert any("disagreed with the record" in m for _, m in p.logs)


def test_the_checks_outcome_is_said_as_it_was():
    c = {"disagreed": [{"kind": "maker", "said": '"A. Cain"'}], "correction": None, "cut": []}
    assert read_stage._check_said(c) == 'its maker or date disagreed with the record ("A. Cain"): corrected'
    c = dict(c, correction="refused", cut=["It is signed."])
    assert read_stage._check_said(c).endswith(": its correction was refused, 1 sentence cut")


def test_the_stage_reads_only_her_held_slices_and_a_slice_added_begins_a_pass(stage, monkeypatch):
    """The grow dialog's slices (operator, 2026-11-30) bind the worker's stage
    as they bind a hand read: what she does not hold is not read, the pass is
    whole within them, and a slice added begins a pass that carries the rest."""
    from app.engines.collections import PLUGIN_REGISTRY
    where = {"met:1": "view=on/photo=first", "met:2": "view=off/department=x/photo=first"}
    monkeypatch.setitem(PLUGIN_REGISTRY, "met-fake",
                        SimpleNamespace(read_slices=lambda rec: {0: where[rec["uid"]]}))
    codex = stage["codex"]
    monkeypatch.setattr(read_run.col, "read", lambda root, name: codex if name == NAME
                        else SimpleNamespace(plugin="met-fake"))
    held = {"slices": ("view=on",)}
    monkeypatch.setattr(read_run, "held_slices", lambda name: held["slices"])
    f = _figs(2)
    stage["src"].put(1, [("met:1", [f[0]]), ("met:2", [f[1]])])
    _gate(stage)
    p = _producer(stage)
    assert _turn(p).asked == 1
    (only,) = _readings(stage)
    assert json.loads(only.read_text())["source"]["slice"] == "view=on/photo=first"
    _turn(p)
    ok, _ = read_run.ready_to_snapshot(stage["root"], NAME)
    assert ok and read_run.progress(stage["root"], NAME)["slices"] == ["view=on"]
    held["slices"] = None                       # every slice now: a new pass
    assert not read_run.ready_to_snapshot(stage["root"], NAME)[0]
    r = _turn(p)
    assert r.asked == 1 and len(_readings(stage)) == 2
    _turn(p)
    assert read_run.ready_to_snapshot(stage["root"], NAME)[0]
    assert read_run.progress(stage["root"], NAME)["slices"] == "all"


def test_slices_that_shrink_keep_the_readings_of_the_slice_dropped(stage, monkeypatch):
    """Slices limit what is READ, never what is kept (Architecture's B2): a
    deletion is the operator's, with its size."""
    from app.engines.collections import PLUGIN_REGISTRY
    where = {"met:1": "view=on/photo=first", "met:2": "view=off/department=x/photo=first"}
    monkeypatch.setitem(PLUGIN_REGISTRY, "met-fake",
                        SimpleNamespace(read_slices=lambda rec: {0: where[rec["uid"]]}))
    codex = stage["codex"]
    monkeypatch.setattr(read_run.col, "read", lambda root, name: codex if name == NAME
                        else SimpleNamespace(plugin="met-fake"))
    held = {"slices": None}
    monkeypatch.setattr(read_run, "held_slices", lambda name: held["slices"])
    f = _figs(2)
    stage["src"].put(1, [("met:1", [f[0]]), ("met:2", [f[1]])])
    _gate(stage)
    p = _producer(stage)
    assert _turn(p).asked == 2
    _turn(p)
    held["slices"] = ("view=on",)
    _turn(p)
    _turn(p)
    assert read_run.ready_to_snapshot(stage["root"], NAME)[0]
    assert len(_readings(stage)) == 2, "the dropped slice's reading stays"
    assert read_run.progress(stage["root"], NAME)["removed"] == 0


def test_an_unreadable_collection_file_is_a_wait_and_begins_no_pass(stage, monkeypatch):
    """Architecture's B1: never "no slice" (a prune of everything) and never
    "every slice" (days of GPU) by mistake."""
    stage["src"].put(1, [("met:1", _figs(1))])
    _gate(stage)
    p = _producer(stage)
    assert _turn(p).asked == 1
    _turn(p)
    before = read_run.progress(stage["root"], NAME)

    def broken(name):
        raise read_run.SlicesUnreadable(f"{name}'s collection file could not be read: bad TOML")
    monkeypatch.setattr(read_run, "held_slices", broken)
    q = _producer(stage)
    assert _turn(q) == f"waits: {NAME}'s collection file could not be read: bad TOML"
    assert len(_readings(stage)) == 1
    assert read_run.progress(stage["root"], NAME)["snapshot"] == before["snapshot"]
    ok, why = read_run.ready_to_snapshot(stage["root"], NAME)
    assert not ok and "could not be read" in why


def test_a_new_step_sister_s_file_reads_every_figure(stage, monkeypatch, tmp_path):
    """RULE 2 (the operator, 2026-12-13: "the step-sisters still are not
    showing all the elements"): `slices = "all"`, never the `[]` that read
    nothing until a hand grew her."""
    import tomllib
    from app.surfaces import louise
    from app.hold import held_file
    from app.hold import recreate
    monkeypatch.setattr(louise.col, "name_of", lambda root, cid: NAME)
    monkeypatch.setattr(held_file, "_held_file", lambda root, name: tmp_path / f"{name}.toml")
    monkeypatch.setattr(recreate, "display_lines", lambda *a, **k: "")
    path = held_file._write_held_file(tmp_path, stage["codex"], None)
    with open(path, "rb") as f:
        assert tomllib.load(f)["slices"] == "all"


def test_a_describer_not_loaded_is_woken_and_an_old_run_s_gate_is_run_again(stage):
    """2026-12-14: VeGa's 404 (the describer unloaded) took the gate of
    12-08 on trust; the woken load was another run and every turn deferred
    at `check`, never gating it."""
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    stage["run"] = "sha256:" + "7" * 64
    stage["unloaded"] = True
    reloads = []
    r = _turn(_producer(stage, reload=lambda: reloads.append(1)))
    assert reloads and read_run.gate_record(stage["root"], NAME)["run_id"] == stage["run"]
    assert r.asked == 1 and len(_readings(stage)) == 1


def test_another_engine_under_the_same_weights_reads_once_its_run_is_gated(stage, monkeypatch):
    """met-described, 2026-12-14: "the load in force runs another engine
    than the Codex's" refused every build after hers. A new engine is a new
    run: gated on that run, then read."""
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    real = _load
    monkeypatch.setitem(globals(), "_load", lambda codex, rid: SimpleNamespace(
        **{**vars(real(codex, rid)), "engine": {"name": "localai/newer"}}))
    stage["run"] = "sha256:" + "9" * 64
    r = _turn(_producer(stage, reload=lambda: None))
    assert read_run.gate_record(stage["root"], NAME)["run_id"] == stage["run"]
    assert r.asked == 1 and len(_readings(stage)) == 1


def test_her_figures_asked_at_once_are_the_slots_her_passing_gate_measured(stage):
    """docs/notes/describer-slots.md: never more at once than were measured."""
    p = _producer(stage)
    assert p.slots == 1, "no gate held: one at a time"
    p._gate = {"passed": True, "slots": 4}
    assert p.slots == 4
    p._gate = {"passed": False, "slots": 4}
    assert p.slots == 1


def test_a_figure_described_is_the_describer_s_real_use_and_its_gate_is_not(isolated_config, stage):
    """#228 (2026-12-15): the describer wrote no use row, so the eviction took
    it for a model loaded by hand and read its use off its CPU — a refused
    re-check found it "used more recently, +1 s from the horizon". A figure
    the stage describes writes the row (app/engines/model_use.py); the gate's readings
    (`model_use.not_work`) write none."""
    from app.engines import model_use
    from app.store import node_state
    node_state.set_worker_state("running")              # the node's store, as on the node
    model_use.reset()
    stage["src"].put(1, [("met:1", _figs(2))])
    _gate(stage)
    assert ("http://m", "describer") not in model_use.last_used(), "a gate's readings are no use"
    before = time.time()
    _turn(_producer(stage))
    assert model_use.last_used()[("http://m", "describer")] >= before - 1, "a figure described is"


# ---- THE WAKE RULE (operator, 2026-12-15, "A") --------------------------------
# Every chat model shares the describer's concurrency group: waking it unloaded
# the chat model and the next question waited 70–240 s. A describer not loaded
# is woken only after WAKE_QUIET_S with no question anywhere on the node.

def test_a_describer_not_loaded_is_not_woken_within_thirty_quiet_minutes(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    stage["warms"] = 0
    quiet = {"s": 12 * 60.0}
    stage["unloaded"] = True
    p = _producer(stage, quiet=lambda: quiet["s"])
    why = _turn(p)
    assert why.startswith("waits: the describer is not loaded, and the node's last question "
                          "ended 12 min ago") and "30 minutes" in why
    assert stage["warms"] == 0 and _readings(stage) == [], "not woken, nothing read"
    assert read_run.progress(stage["root"], NAME)["why"] == why, "said on her card"
    quiet["s"] = read_stage.WAKE_QUIET_S
    stage["unloaded"] = True
    r = _turn(p)
    assert stage["warms"] >= 1 and r.asked == 1 and len(_readings(stage)) == 1, "quiet: woken, read"


def test_a_describer_already_loaded_is_read_whatever_the_quiet(stage):
    """Reading a loaded describer unloads nothing: the rule is the wake's."""
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    stage["warms"] = 0
    r = _turn(_producer(stage, quiet=lambda: 60.0))
    assert r.asked == 1 and len(_readings(stage)) == 1
    assert stage["warms"] == 0, "asked without the waking call"


def test_a_describer_gone_by_the_turn_s_check_is_not_woken_and_nothing_is_written(stage):
    """Loaded when `blocked` asked, unloaded by a question's chat before the
    turn's first check: the check asks without waking and defers."""
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    _gate(stage)
    stage["warms"] = 0
    real, n = stage["get"], {"loads": 0}

    def get(url, timeout=None, params=None):
        if url.endswith("/vega/loads"):
            n["loads"] += 1
            if n["loads"] > 1:
                return SimpleNamespace(status_code=404, json=lambda: {})
        return real(url, timeout=timeout, params=params)
    stage["get"] = get
    r = _turn(_producer(stage, quiet=lambda: 0.0))
    assert "the describer is not loaded, and a person's question holds the node" in r.deferred
    assert stage["warms"] == 0 and _readings(stage) == []


def test_the_worker_gives_the_reader_the_node_s_quiet():
    import inspect
    from app.node import worker_models
    assert "quiet=dispatch.question_quiet_s" in inspect.getsource(worker_models._sync_model_pass)
