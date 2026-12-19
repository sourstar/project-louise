"""The two-arm chat timing (tools/measure/chat_speed_ab.py; the operator, 2026-12-04: "Test them quickly in this
way: 1. Paused node 2. Warm load 3. Same workload for each one, keep them busy for 5 min, monitor that the GPU load
in both cases is comparable. 4. Report time to first to token and overall tok/s").

Held here: a streamed answer's time to first token, tokens and decode time, read with Ask's own parser; the
request every arm gets (greedy, the same max_tokens with ignore_eos); the warm load and the warm replay left out of
the window; the summary's arithmetic; the GPU's busy shares and whether two arms' are comparable; a node not
paused refused; the questions a deterministic subset of the operator's five languages."""
import json

import httpx
import pytest

from app.store import config
from tools.measure import chat_speed_ab as ab


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _client(clock: Clock, sent: list[dict], *, prefill_s: float = 0.5, per_token_s: float = 0.01):
    """A LocalAI stand-in: each request streams max_tokens tokens, the first after prefill_s, then one every
    per_token_s, by advancing the fake clock as the stream is read."""
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        n = body["max_tokens"]

        def chunks():
            clock.t += prefill_s
            for i in range(n):
                if i:
                    clock.t += per_token_s
                yield f"data: {json.dumps({'choices': [{'delta': {'content': 'x'}}]})}\n\n".encode()
            usage = {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": n}}
            yield f"data: {json.dumps(usage)}\n\n".encode()
            yield b"data: [DONE]\n\n"
        return httpx.Response(200, content=chunks(), headers={"content-type": "text/event-stream"})
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def _openai(monkeypatch):
    monkeypatch.setattr(config, "CHAT_API", "openai")


def test_one_streamed_request_s_first_token_tokens_and_decode_time():
    clock, sent = Clock(), []
    got = ab.stream_once(_client(clock, sent), "http://l", "arm", [{"role": "user", "content": "q"}], 11, clock)
    assert got["ttft_s"] == pytest.approx(0.5) and got["tokens"] == 11 and got["prompt_tokens"] == 1000
    assert got["decode_s"] == pytest.approx(0.1)
    (body,) = sent
    assert body["stream"] is True and body["ignore_eos"] is True and body["max_tokens"] == 11
    assert (body["temperature"], body["seed"]) == (0, 0), "greedy: the same work for every arm"
    assert body["cache_prompt"] is False, "no shared prefix reused: TTFT is the whole prompt's prefill"


def test_an_arm_s_window_leaves_out_the_load_and_the_warm_replay():
    clock, sent = Clock(), []
    prompts = [[{"role": "user", "content": "a"}], [{"role": "user", "content": "b"}]]
    got = ab.run_arm(_client(clock, sent), "http://l", "arm", prompts, seconds=3.0, max_tokens=51, clock=clock,
                     wall=clock)
    assert sent[0]["max_tokens"] == 1 and sent[0]["messages"][0]["content"] == "Say OK.", "the load, left out"
    assert sent[1]["messages"] == prompts[0], "the warm replay, left out"
    rows = got["rows"]
    assert len(rows) == len(sent) - 2 and [r["prompt"] for r in rows][:3] == [0, 1, 0], "round robin"
    s = got["summary"]
    assert s["requests"] == len(rows) and s["ttft_median_s"] == pytest.approx(0.5)
    assert s["decode_tok_s_median"] == pytest.approx(100.0)
    assert s["overall_tok_s"] == pytest.approx(len(rows) * 51 / s["window_s"], rel=1e-3)
    assert s["prefill_tok_s_median"] == pytest.approx(2000.0)


def test_the_gpu_busy_shares_and_whether_two_arms_are_comparable():
    answer = {"cards": {"b70": [{"t": 1.0, "busy": 0.9}, {"t": 2.0, "busy": 0.8}, {"t": 9.0, "busy": 0.1},
                                {"t": 1.5, "busy": None}],
                        "igpu": [{"t": 1.0, "busy": 0.0}]}}
    a = ab.busy_means(answer, 0.5, 5.0)
    assert a == {"b70": 0.85, "igpu": 0.0}, "the window only; a second with no figure left out"
    assert ab.comparable({"x": a, "y": {"b70": 0.83, "igpu": 0.0}}, 0.05)["comparable"] is True
    far = ab.comparable({"x": a, "y": {"b70": 0.6, "igpu": 0.0}}, 0.05)
    assert far["comparable"] is False and far["card"] == "b70" and far["spread"] == pytest.approx(0.25)
    assert ab.comparable({"x": {}, "y": {}}, 0.05)["comparable"] is None


def test_a_node_not_paused_is_refused(tmp_path, monkeypatch):
    from app.store import node_state
    monkeypatch.setattr(node_state, "peek_worker_state", lambda: "running")
    with pytest.raises(SystemExit, match="pause it first"):
        ab.run(tmp_path, ["a", "b"], 300, 256, 0.05)


def test_the_questions_are_a_deterministic_subset_of_the_operator_s_five():
    q = ab.questions(2)
    assert [lang for lang, _ in q] == ["en", "en", "it", "it", "de", "de", "fr", "fr", "es", "es"]
    assert q == ab.questions(2)


def test_the_report_names_the_time_to_first_token_and_the_overall_rate():
    report = {"node": "paused", "seconds": 300, "max_tokens": 256, "prompts": 12,
              "arms": {"a": {"load_s": 9.1, "busy": {"b70": 0.9}, "summary": ab.summary(
                  [{"ttft_s": 0.5, "decode_s": 2.55, "tokens": 256, "prompt_tokens": 4000}], 3.05)}},
              "gpu": {"card": "b70", "comparable": True, "spread": 0.0}}
    md = ab.markdown(report)
    assert "TTFT median s" in md and "overall tok/s" in md and "| a | 1 | 9.1 | 0.5 |" in md and "90%" in md


def test_each_arm_runs_alone_the_others_unloaded_before_it_and_it_after(tmp_path, monkeypatch):
    """The node, 2026-12-04: arm 2's load was refused (no_room_on_device) with arm 1 still loaded under its pin."""
    import contextlib

    from app.engines import model_load, model_pins
    from app.store import node_state
    (tmp_path / "prompts.jsonl").write_text(json.dumps({"messages": [{"role": "user", "content": "q"}]}) + "\n",
                                            encoding="utf-8")
    events: list[tuple[str, str]] = []
    loaded = {"embedder", "a"}
    monkeypatch.setattr(node_state, "peek_worker_state", lambda: "paused")
    monkeypatch.setattr(config, "GPU_PROBE_URL", "")

    def unload(url, m):
        events.append(("unload", m))
        loaded.discard(m)
        return True

    @contextlib.contextmanager
    def holding(url, m, holder):
        events.append(("pin", m))
        yield

    def run_arm(client, url, m, prompts, seconds, max_tokens):
        events.append(("run", m))
        loaded.add(m)
        return {"model": m, "load_s": 1.0, "start": 0.0, "end": 1.0, "rows": [],
                "summary": ab.summary([{"ttft_s": 0.5, "decode_s": 1.0, "tokens": 10, "prompt_tokens": 100}], 1.5)}
    monkeypatch.setattr(model_load, "unload", unload)
    monkeypatch.setattr(model_load, "loaded_models", lambda server, max_age_s=None: frozenset(loaded))
    monkeypatch.setattr(model_pins, "holding", holding)
    monkeypatch.setattr(ab, "run_arm", run_arm)
    assert ab.run(tmp_path, ["a", "b"], 1.0, 10, 0.05) == 0
    assert events == [("unload", "b"), ("pin", "a"), ("run", "a"), ("unload", "a"),
                      ("unload", "a"), ("pin", "b"), ("run", "b"), ("unload", "b")]
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["arms"]["a"]["loaded_beside"] == ["embedder"], "what else held the card is said"
    assert report["arms"]["b"]["loaded_beside"] == ["embedder"]
    assert "Loaded beside each arm: a: embedder; b: embedder." in (tmp_path / "report.md").read_text(encoding="utf-8")
