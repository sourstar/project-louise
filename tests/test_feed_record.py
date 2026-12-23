"""The feed recorded as sent, and replayed alone (operator, 2026-12-21;
app/engines/feed_record.py, tools/measure/feed_replay.py, measuring.md §15)."""
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.engines import embeddings, feed_record
from app.rage import dispatch
from tools.measure import feed_replay


@pytest.fixture(autouse=True)
def _nothing_armed():
    yield
    for n in list(feed_record._armed):
        feed_record.disarm(n)


def _collection(tmp_path, name="eurlex"):
    state = tmp_path / name / "state"
    state.mkdir(parents=True)
    return SimpleNamespace(name=name, manifest_path=state / "manifest.sqlite")


def _lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_a_request_is_recorded_as_sent_only_while_armed_and_the_end_says_its_holes(tmp_path):
    c = _collection(tmp_path)
    out = tmp_path / "feed.jsonl"
    with dispatch.working_as(dispatch.Level.CORPUS, c.name):
        embeddings._feed(SimpleNamespace(), "http://e/v1/embeddings", {"input": ["a"]}, ["a"],
                         1.0, 0.1, SimpleNamespace(status_code=200), {})
    assert not out.exists(), "nothing armed, nothing written"
    feed_record.write_control(c.manifest_path.parent, out, minutes=5)
    feed_record.watch(c)
    with dispatch.working_as(dispatch.Level.CORPUS, c.name):
        embeddings._feed(SimpleNamespace(), "http://e/v1/embeddings", {"input": ["t:a", "t:b"], "model": "m"},
                         ["a", "b"], 10.0, 0.25, SimpleNamespace(status_code=200),
                         {"usage": {"prompt_tokens": 7}})
    with dispatch.working_as(dispatch.Level.CORPUS, "another"):
        embeddings._feed(SimpleNamespace(), "http://e/v1/embeddings", {"input": ["x"]}, ["x"],
                         11.0, 0.1, SimpleNamespace(status_code=200), {})
    (c.manifest_path.parent / feed_record.CONTROL).unlink()
    feed_record.watch(c)                       # the control gone: the recording ends
    [line, end] = _lines(out)
    assert line["body"] == {"input": ["t:a", "t:b"], "model": "m"} and line["plain"] == ["a", "b"]
    assert (line["sent"], line["took"], line["tokens"], line["texts"], line["status"]) == (10.0, 0.25, 7, 2, 200)
    assert end["dropped"] == 0 and end["capped"] is False


def test_a_recording_ends_at_its_cap_and_at_its_time(tmp_path):
    out = tmp_path / "f.jsonl"
    feed_record.arm("c", out, time.time() + 60, max_bytes=10)
    for i in range(3):
        feed_record.note("c", url="u", body={}, sent=i, took=0.1, status=200, tokens=1, plain=["x"])
    feed_record._armed.get("c") and feed_record._armed["c"].thread.join(timeout=5)
    lines = _lines(out)
    assert len(lines) == 2 and lines[-1]["capped"] is True, "one line past the cap ends it, whole"
    out2 = tmp_path / "g.jsonl"
    feed_record.arm("d", out2, time.time() - 1)
    feed_record.note("d", url="u", body={}, sent=0, took=0.1, status=200, tokens=1, plain=["x"])
    assert "d" not in feed_record._armed
    assert [x for x in _lines(out2) if "sent" in x] == []


def test_a_full_queue_drops_and_counts_never_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(feed_record, "QUEUE_MAX", 1)
    rec = feed_record._Recording("c", tmp_path / "h.jsonl", time.time() + 60, feed_record.MAX_BYTES)
    feed_record._armed["c"] = rec                       # armed, its writer not started
    for i in range(3):
        feed_record.note("c", url="u", body={}, sent=i, took=0.1, status=200, tokens=1, plain=["x"])
    assert rec.dropped >= 2


def _feed(n=6, lanes=2):
    out = []
    for i in range(n):
        lane = f"coalesce-c-{i % lanes}"
        out.append({"sent": 100.0 + i * 0.5, "took": 0.4, "lane": lane, "url": "http://w/v1/embeddings",
                    "status": 200, "tokens": 100, "texts": 2, "body": {"input": [f"t{i}", "u"]},
                    "plain": [f"p{i}", "q"]})
    return out


def test_the_production_side_reads_span_rates_and_the_time_between_a_lanes_requests():
    prod = feed_replay.production(_feed())
    assert prod["requests"] == 6 and prod["lanes"] == 2 and prod["tokens"] == 600
    assert prod["span_s"] == pytest.approx(2.9) and prod["tokens_per_s"] == pytest.approx(600 / 2.9, abs=0.1)
    lane = prod["per_lane"]["coalesce-c-0"]
    assert lane["requests"] == 3 and lane["between_s"] == pytest.approx(1.2)


def test_the_replay_sends_the_same_bodies_in_order_or_the_plain_texts_to_an_engine():
    sent = []

    def post(url, body):
        sent.append((url, body))
        return 200, {"usage": {"prompt_tokens": 100}}
    rep = feed_replay.replay(_feed(), lanes=1, post=post)
    assert [b for _u, b in sent] == [d["body"] for d in _feed()] and rep["tokens"] == 600 and not rep["failed"]
    sent.clear()
    feed_replay.replay(_feed(2), lanes=2, raw="http://engine:8080/", model="nemo", post=post)
    assert {u for u, _ in sent} == {"http://engine:8080/v1/embeddings"}
    assert sorted(b["input"][0] for _u, b in sent) == ["p0", "p1"] and all(b["model"] == "nemo" for _u, b in sent)
    cmp = feed_replay.compare({"tokens_per_s": 50.0}, {"tokens_per_s": 100.0})
    assert cmp == {"unit": "tokens_per_s", "production": 50.0, "replay": 100.0, "production_share_of_replay": 0.5}


def test_two_model_ids_split_the_lanes_and_are_reported_each():
    """Sweep item 3 (2026-12-23): one engine's two processes, as two LocalAI
    model ids, on the same lanes as one id alone. Through the recorded door
    each body is the recorded one, its tagged inputs byte for byte, with only
    `model` replaced: a vega- model refuses an untagged input."""
    sent = []

    def post(url, body):
        sent.append((url, body))
        time.sleep(0.02)                   # an engine's answer takes time: both lanes take work
        return 200, {"usage": {"prompt_tokens": 10}}
    feed = _feed(4)
    rep = feed_replay.replay(feed, lanes=2, models=["nemo", "nemo-b"], post=post)
    assert sorted({b["model"] for _u, b in sent}) == ["nemo", "nemo-b"] and len(sent) == len(feed)
    assert {u for u, _b in sent} == {"http://w/v1/embeddings"}, "the recorded door"
    recorded = {json.dumps(d["body"]["input"]) for d in feed}
    assert {json.dumps(b["input"]) for _u, b in sent} == recorded, "the recorded inputs, byte for byte"
    assert all(set(b) == {"input", "model"} for _u, b in sent), "only `model` added or replaced"
    assert set(rep["per_model"]) == {"nemo", "nemo-b"}
    assert sum(v["requests"] for v in rep["per_model"].values()) == len(feed)
    sent.clear()
    one = feed_replay.replay(feed, lanes=2, post=post)
    assert "per_model" not in one and one["lanes"] == rep["lanes"] == 2
    assert [b for _u, b in sent] != [] and all("model" not in b for _u, b in sent), "one id: the bodies as recorded"
    sent.clear()
    feed_replay.replay(feed, lanes=2, raw="http://engine:8080", models=["a", "b"], post=post)
    assert {b["model"] for _u, b in sent} == {"a", "b"} and all(b["input"][0].startswith("p") for _u, b in sent)


def test_a_feed_with_holes_is_refused(tmp_path, capsys):
    f = tmp_path / "f.jsonl"
    f.write_text("\n".join(json.dumps(d) for d in _feed()) + "\n" + json.dumps({"end": 1, "dropped": 3}) + "\n")
    assert feed_replay.main([str(f)]) == 2
    assert "dropped 3" in capsys.readouterr().err
