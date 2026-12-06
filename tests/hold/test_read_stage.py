"""THE READ STAGE (app/hold/read_stage.py; docs/notes/step-read-stage.md): a
step-sister's figures read by the worker, a figure at a time, from a cursor,
under the mode rule and the two checks, each description written under the
author in force (docs/notes/step-sister-authors-amendment.md, 2026-12-06: no
read gate). Source, model server and VeGa faked; the figures containers and
the reading files real."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.hold import codex as cx
from app.hold import describer as dsc
from app.hold import figures as figs_mod
from app.hold import model_pass, read_run, read_stage, seed, step_create
from app.hold import runs as runs_mod
from app.hold import shard as shard_mod
from app.pack import records
from app.plugins.step import source as step_source
from tests.hold.test_codex_step import _step
from tests.hold.test_read_run import WEIGHTS, _jpeg, _load, sse_stream

NAME = "met-described"
DESCRIBER = (b"name: describer\nconcurrency_groups: [louise-large-chat]\n"
             b"parameters:\n  model: Qwen3.6-35B-A3B-Q4_K_M.gguf\n")
FILES = {
    "describer": DESCRIBER.decode(),
    "chat-35b": "name: chat-35b\nparameters:\n  model: Qwen3.6-35B-A3B-Q4_K_M.gguf\n",
    "chat-qwen4": "name: chat-qwen4\nparameters:\n  model: Qwen4-35B-A3B-Q4_K_M.gguf\n",
    "chat-9b": "name: chat-9b\nparameters:\n  model: Qwen3.5-9B-Q4_K_M.gguf\n",
}
RUN = "sha256:" + "5" * 64
OTHER = "sha256:" + "9" * 64


def _author(weights: str = WEIGHTS, label: str = "Qwen3.6-35B-A3B-Q4_K_M") -> dict:
    """The two tags her pass writes under: the describer file's label, the
    load's weights, the platform prompt's sha256."""
    return step_source.model_method(label, weights, step_create.defaults()["prompt"])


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
    codex = cx.from_dict(_step())
    src = Source(tmp_path / "met-shard")
    st = {"codex": codex, "snapshots": ["2026-12"], "mode": "query",
          "chats": {"query": "chat-35b", "embed": "chat-9b", "custom": ""},
          "run": RUN, "weights": WEIGHTS, "no_load": 0,
          "files": dict(FILES), "text": lambda body: "A described figure.",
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
            if st["no_load"]:                    # the describer is not loaded now
                st["no_load"] -= 1
                return SimpleNamespace(status_code=404, json=dict)
            return SimpleNamespace(status_code=200, json=lambda: {"run_id": st["run"]})
        name = url.rsplit("/", 1)[1]
        return SimpleNamespace(status_code=200, json=lambda: {"config": st["files"][name]})

    def load_in_force(server, model, vega_url, *, get=None, post=None, warm_up=True):
        st["warms"] += 1
        return _load(st["run"], st["weights"])
    monkeypatch.setattr(read_run.step_create, "load_in_force", load_in_force)
    monkeypatch.setattr(runs_mod, "describe", lambda server, rid, **k: _load(rid, st["weights"]))

    def post(url, json, timeout):
        return SimpleNamespace(status_code=200, json=lambda: {"choices": [{"message": {
            "content": st["text"](json)}}]})

    def text(body):
        st["streamed"].append(body)
        return st["text"](body)
    st.update(get=get, post=post, stream=sse_stream(text))
    return st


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


def test_a_turn_costs_its_figures_never_the_corpus_resuming_from_the_cursor(stage):
    f = _figs(6)
    stage["src"].put(1, [(f"met:{i}", [f[i]]) for i in range(6)])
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
    p = _producer(stage)
    _turn(p)
    assert stage["warms"] == 1, "the turn's first check may wake the describer; no other"
    assert stage["loads_asked"] == 1 + 3, ("the author learnt from /vega/loads once, and each "
                                           "reading's check after reads it, never warms")


def test_a_figure_held_is_carried_and_not_asked(stage):
    f = _figs(3)
    stage["src"].put(1, [(f"met:{i}", [b]) for i, b in enumerate(f)])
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


def test_an_undecodable_figure_is_a_fault_without_asking_the_model(stage):
    bad = b"not an image at all"
    stage["src"].put(1, [("met:1", [bad]), ("met:2", [_jpeg(9)])])
    r = _turn(_producer(stage))
    assert r.asked == 1 and r.cheap == 1 and len(stage["streamed"]) == 1
    assert "does not decode" in next(iter(dsc.read_errors(
        read_run.errors_path(stage["root"], NAME)).values()))["error"]


# -------------------------------------------------------------- the mode rule

def test_the_mode_rule_reads_only_where_the_mode_s_chat_shares_the_describer_s_weights(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    stage["mode"] = "embed"
    why = _turn(_producer(stage))
    assert why.startswith("waits for query mode") and "chat-9b" in why
    stage["chats"]["query"] = "chat-qwen4"
    why = _turn(_producer(stage))
    assert "not the chat model of any mode" in why and "query: chat-qwen4" in why
    assert read_run.progress(stage["root"], NAME)["why"] == why, "the reason reaches woken.json"
    stage["chats"]["query"] = "chat-35b"
    stage["mode"] = "query"
    assert _turn(_producer(stage)).asked == 1


def test_each_description_carries_the_author_in_force_learnt_without_waking(stage):
    """No read gate (2026-12-06): her pass reads at once, under the author the
    load in force names — its weights from VeGa, its label from the model file,
    the prompt's sha256 — kept in `read-progress.json` `method`."""
    stage["src"].put(1, [("met:1", [_jpeg(3)]), ("met:2", [_jpeg(5)])])
    r = _turn(_producer(stage))
    assert r.asked == 2 and stage["warms"] == 1, "only the turn's first check may wake it"
    assert read_run.progress(stage["root"], NAME)["method"] == _author()
    for f in _readings(stage):
        body = json.loads(f.read_text())
        assert body["method"] == _author() and "consistency" not in body
        assert f.stem == str(step_source.native_id(body["source"]["uid"], body["figure_sha256"], _author()))


def test_a_describer_not_loaded_is_woken_once_to_learn_her_author(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    stage["no_load"] = 1
    r = _turn(_producer(stage))
    assert r.asked == 1 and stage["warms"] == 2, "woken once to learn the author, once by the first check"
    assert read_run.progress(stage["root"], NAME)["method"] == _author()


def test_another_author_in_force_begins_her_pass_again_beside_the_last(stage):
    f = _figs(2)
    stage["src"].put(1, [("met:1", [f[0]]), ("met:2", [f[1]])])
    t = {"now": 0.0}
    p = _producer(stage, clock=lambda: t["now"])
    assert _turn(p).asked == 2
    assert _turn(p).idle == "read met 2026-12 whole"
    # a pass read whole asks VeGa at most once per PEEK_EVERY_S: an idle
    # stage costs no request a round
    asked = stage["loads_asked"]
    for _ in range(3):
        assert _turn(p) == "read met 2026-12 whole: waits for her source's next snapshot"
    assert stage["loads_asked"] == asked + 1
    # another describer loaded (new weights, a new run): once the interval
    # has passed, her pass begins again under its tags, and what the first
    # described stays
    stage["run"], stage["weights"] = "sha256:" + "7" * 64, OTHER
    assert "whole" in _turn(p), "not asked again within the interval"
    t["now"] += read_stage.PEEK_EVERY_S
    assert _turn(p).asked == 2
    got = {json.dumps(json.loads(x.read_text())["method"], sort_keys=True) for x in _readings(stage)}
    assert len(_readings(stage)) == 4
    assert got == {json.dumps(m, sort_keys=True) for m in (_author(), _author(OTHER))}
    assert read_run.progress(stage["root"], NAME)["method"] == _author(OTHER)
    assert any("begins again" in m for _, m in p.logs)


def test_another_author_loaded_during_a_reading_defers_it_and_the_next_turn_reads_under_it(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])

    def text(body):
        stage["run"], stage["weights"] = "sha256:" + "8" * 64, OTHER
        return "read while another describer was loaded"
    stage["text"] = text
    p = _producer(stage)
    r = _turn(p)
    assert r.deferred and "not the author her pass writes under" in r.deferred
    assert _readings(stage) == [], "nothing written under the first author's tags"
    stage["text"] = lambda body: "A described figure."
    assert _turn(p).asked == 1
    [f] = _readings(stage)
    assert json.loads(f.read_text())["method"] == _author(OTHER)


def test_a_load_that_moves_during_a_reading_writes_nothing_of_it(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)]), ("met:2", [_jpeg(5)])])

    def text(body):
        stage["run"] = "sha256:" + "8" * 64
        return "read under a load that moved"
    stage["text"] = text
    r = _turn(_producer(stage))
    assert r.deferred and _readings(stage) == []
    assert read_run.progress(stage["root"], NAME)["cursor"] is None


def test_a_question_cancels_the_reading_and_it_is_read_after(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    p = _producer(stage)
    r = _turn(p, question=lambda: True)
    assert r.stood_aside and _readings(stage) == []
    assert _turn(p).asked == 1


def test_a_hand_read_and_the_stage_never_read_at_once(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
    with read_run.read_lock(stage["root"], NAME):
        why = _turn(_producer(stage))
    assert "another reader holds" in why
    assert _turn(_producer(stage)).asked == 1


def test_the_lock_is_let_go_at_the_turn_s_end(stage):
    stage["src"].put(1, [("met:1", [_jpeg(3)])])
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
