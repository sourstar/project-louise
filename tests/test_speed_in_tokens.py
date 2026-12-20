"""THE SPEED IN TOKENS A SECOND (operator, 2026-12-20: chunks a second "is
highly misleading because the chunk is not a unit that has the same size
across the collections"; "C work on it"; then "it is really advisable,
highly advisable to have this measure as a global throughput ... If I have
one collection embedding or 10 collections embedding, what I also want to
see is the overall throughput, if it stays somehow stable, or I have drops
when I add more collection, or vice versa").

The count is the encoder server's own, read where its answer is read:

  - `usage.prompt_tokens` of an OpenAI-style answer, `prompt_eval_count` of
    Ollama's, through VeGa's wrapper the same body; an answer that states
    none, or zero, is counted as texts UNTOLD, never as no tokens;
  - the recorder keeps them per (server, model, collection), the card record
    writes each second's under its gate, and two ticks of one second add;
  - a window's tokens a second is given only where every answer of it
    stated its tokens — a part of them over the whole window reads low;
  - the whole node's row sums every collection and names its encoders; the
    levels sort a window's minutes by how many collections were embedding,
    each with the swing of its own minutes, leaving out the minutes that
    would say something else (a query, a short record, a dry feed, an
    answer without tokens);
  - the Library's card shows tokens a second where known and chunks a second
    where the server states none; the System page shows the whole node's.
"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.engines import collections as collections_mod, embeddings, model_load
from app.node import collection_card
from app.rage import bench, card_record as cr, dispatch, keep
from app.store import stats
from app.surfaces import web
from tools import sched_report

PDEV = "0000:03:00.0"
URL = "http://localai:8080"
MODEL = "nemotron-colembed-3b"
T0 = 1_762_000_020            # a whole minute's first second
OPENAI = collections_mod.EmbedRecipe(url=URL, api="openai", model=MODEL, dtype="f32", ctx=512)
OLLAMA = collections_mod.EmbedRecipe(url="http://ollama:11434", api="ollama", model="bge-m3",
                                     dtype="f32", ctx=512)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    stats.recorder().reset()
    dispatch.reset()
    keep.reset()
    monkeypatch.setattr(bench, "_shown_memo", {"at": 0.0, "dir": None, "got": None})
    yield
    stats.recorder().reset()
    dispatch.reset()
    keep.reset()


# ---------------------------------------------------------------- what an answer states

@pytest.mark.parametrize("answer, tokens", [
    ({"data": [], "usage": {"prompt_tokens": 12, "total_tokens": 12}}, 12),
    ({"embeddings": [], "prompt_eval_count": 7}, 7),
    ({"data": [], "usage": {"prompt_tokens": 0, "total_tokens": 0}}, None),   # LocalAI before 5.3.0
    ({"data": []}, None),
    ({"data": [], "usage": None}, None),
    ({"data": [], "usage": {"prompt_tokens": True}}, None),
    ({"data": [], "usage": {"prompt_tokens": "12"}}, None),
    ({"data": [], "usage": {"prompt_tokens": -3}}, None),
    ([], None),
    (None, None),
])
def test_an_answer_s_tokens_are_what_it_states_and_zero_is_none_stated(answer, tokens):
    assert embeddings.stated_tokens(answer) == tokens


@pytest.fixture
def served(monkeypatch):
    """The real client up to its POST: the gate, the keep, the parse and the
    note are its own; the server's answer is the test's."""
    answers: list[dict] = []
    monkeypatch.setattr(embeddings, "_warm_first", lambda *a, **k: None)
    monkeypatch.setattr(model_load, "context_on_demand", lambda url, model: False)

    def post(recipe, url, *, timeout, **kw):
        return httpx.Response(200, request=httpx.Request("POST", url), json=answers.pop(0))
    monkeypatch.setattr(embeddings, "_post", post)
    return answers


def _openai(n: int, **more) -> dict:
    return {"object": "list", "model": MODEL,
            "data": [{"index": i, "embedding": [0.5, 0.25], "object": "embedding"}
                     for i in range(n)], **more}


def test_the_client_counts_the_tokens_of_an_openai_answer_for_its_collection(served):
    served += [_openai(3, usage={"prompt_tokens": 41, "total_tokens": 41}),
               _openai(2, usage={"prompt_tokens": 9, "total_tokens": 9})]
    with dispatch.working_as(dispatch.Level.CORPUS, "wikidata"):
        assert len(embeddings._request_sent(["a", "b", "c"], 5.0, OPENAI)) == 3
        embeddings._request_sent(["d", "e"], 5.0, OPENAI)
    (key, told), = stats.recorder().stated().items()
    assert key == (URL, MODEL, "wikidata")
    assert told[:2] == (50, 5) and told[2] >= 0.0 and told[3] == 0


def test_an_answer_without_usage_is_texts_untold_never_no_tokens(served):
    served += [_openai(3), _openai(2, usage={"prompt_tokens": 0, "total_tokens": 0}),
               _openai(1, usage={"prompt_tokens": 6, "total_tokens": 6})]
    for batch in (["a", "b", "c"], ["d", "e"], ["f"]):
        embeddings._request_sent(batch, 5.0, OPENAI)
    assert stats.recorder().stated()[(URL, MODEL, "-")][:2] == (6, 1), "outside a collection: '-'"
    assert stats.recorder().stated()[(URL, MODEL, "-")][3] == 5


def test_the_client_counts_ollama_s_prompt_eval_count(served):
    served.append({"model": "bge-m3", "embeddings": [[0.5, 0.25], [0.5, 0.25]],
                   "prompt_eval_count": 17})
    with dispatch.working_as(dispatch.Level.CORPUS, "gutenberg"):
        embeddings._request_sent(["a", "b"], 5.0, OLLAMA)
    assert stats.recorder().stated()[("http://ollama:11434", "bge-m3", "gutenberg")][:2] == (17, 2)


def test_through_vega_the_same_body_states_them(tmp_path, monkeypatch):
    """A `vega-` model's answer is LocalAI's own body, read by the one parse
    that keeps its vectors' bytes (app/vega/client.py `parse_answer`)."""
    from tests.vega.test_embedding_path import LocalAI, RECIPE, Vega, VEGA_URL
    from app.engines import run_check
    from app.store import config
    v = Vega(tmp_path)
    la = LocalAI(v)

    def post(url, **kw):
        r = la.post(url, **kw)
        body = json.loads(r.content)
        body["usage"] = {"prompt_tokens": 23, "total_tokens": 23}
        return httpx.Response(200, request=r.request, content=json.dumps(body).encode(),
                              headers={"content-type": "application/json"})
    monkeypatch.setattr(config, "VEGA_URL", VEGA_URL)
    monkeypatch.setattr(embeddings.httpc, "get", v.get)
    monkeypatch.setattr(run_check.httpx, "get", v.get)
    monkeypatch.setattr(embeddings.httpc, "post", post)
    monkeypatch.setattr(embeddings, "_warm_first", lambda *a, **k: None)
    monkeypatch.setattr(model_load, "context_on_demand", lambda url, model: False)
    with dispatch.working_as(dispatch.Level.CORPUS, "pubmed"):
        vectors = embeddings._request_sent(["one", "two"], 5.0, RECIPE)
    assert len(vectors) == 2
    assert stats.recorder().stated()[(RECIPE.url, RECIPE.model, "pubmed")][:2] == (23, 2)
    assert stats.recorder().stated()[(RECIPE.url, RECIPE.model, "pubmed")][3] == 0


def test_the_recorder_keeps_told_and_untold_apart_and_reset_forgets_both():
    r = stats.recorder()
    r.record_stated(URL, MODEL, "wikidata", tokens=100, texts=4, seconds=0.5)
    r.record_stated(URL, MODEL, "wikidata", tokens=None, texts=3, seconds=0.4)
    r.record_stated(URL, MODEL, "wikidata", tokens=0, texts=2, seconds=0.4)
    assert r.stated() == {(URL, MODEL, "wikidata"): (100, 4, 0.5, 5)}
    r.reset()
    assert r.stated() == {}


# ---------------------------------------------------------------- the card record

def _recorder(tmp_path, stated: dict, t: list) -> cr.CardRecorder:
    return cr.CardRecorder("u", tmp_path, gates=lambda: {}, feeders=lambda: {},
                           claim=lambda: False, done=lambda: {}, stated=lambda: dict(stated),
                           fetch=lambda url, since: {"cards": {}}, wall=lambda: t[0])


def _lines(out: Path) -> list[dict]:
    return [json.loads(l) for f in sorted(out.glob("*.jsonl")) for l in f.read_text().splitlines()]


def test_each_second_records_the_tokens_stated_in_it_under_their_gate(tmp_path):
    key = (URL, MODEL, "wikidata")
    stated = {key: (1000, 40, 2.0, 0)}                 # what stood before the recorder started
    t = [float(T0)]
    rec = _recorder(tmp_path, stated, t)
    rec.tick()                                         # the baseline: nothing of before is written
    t[0] += 1
    stated[key] = (1811, 56, 2.9412, 0)
    rec.tick()
    t[0] += 1
    rec.tick()                                         # nothing new
    t[0] += 1
    stated[key] = (1811, 56, 2.9412, 16)               # an answer that stated none
    rec.tick()
    rec.flush(final=True)
    rows = _lines(tmp_path)
    assert [r.get("gates") for r in rows] == [
        None,
        {URL: {"running": 0, "waiting": 0, "served": {},
               "tokens": {MODEL: {"wikidata": [811, 16, 0.941]}}}},
        None,
        {URL: {"running": 0, "waiting": 0, "served": {},
               "tokens": {MODEL: {"wikidata": [0, 0, 0.0, 16]}}}}]


def test_two_ticks_of_one_second_add_their_tokens(tmp_path):
    key = (URL, MODEL, "wikidata")
    stated = {key: (0, 0, 0.0, 0)}
    t = [float(T0)]
    rec = _recorder(tmp_path, stated, t)
    rec.tick()
    stated[key] = (300, 8, 0.5, 0)
    rec.tick()
    stated[key] = (700, 16, 1.25, 4)
    rec.tick()
    rec.flush(final=True)
    row, = _lines(tmp_path)
    assert row["gates"][URL]["tokens"] == {MODEL: {"wikidata": [700, 16, 1.25, 4]}}


def test_a_source_that_fails_writes_no_tokens_and_never_ends_the_record(tmp_path):
    t = [float(T0)]

    def broken():
        raise RuntimeError("no recorder")
    rec = cr.CardRecorder("u", tmp_path, gates=lambda: {}, feeders=lambda: {},
                          claim=lambda: False, done=lambda: {}, stated=broken,
                          fetch=lambda url, since: {"cards": {}}, wall=lambda: t[0])
    rec.tick()
    t[0] += 1
    rec.tick()
    rec.flush(final=True)
    assert all("gates" not in r for r in _lines(tmp_path))


def _write(out: Path, start: int, seconds: int, per_second: dict[str, int | None], *,
           texts: int = 16, busy: float | None = 0.95, query: bool = False, backlog: bool = True,
           model: str = MODEL, chunks: int = 16, tokens_key: bool = True) -> None:
    """`seconds` lines from `start`: each collection of `per_second` embeds
    that many tokens a second (None: its answers state none)."""
    out.mkdir(parents=True, exist_ok=True)
    for i in range(seconds):
        sec = start + i
        told = {name: ([n, texts, 0.9] if n is not None else [0, 0, 0.0, texts])
                for name, n in per_second.items()}
        gate = {"running": 2, "waiting": 0, "served": {n: 0.9 for n in per_second}}
        if tokens_key:
            gate["tokens"] = {model: told}
        row = {"t": sec, "q": int(query), "cards": None if busy is None else {PDEV: busy},
               "gates": {URL: gate},
               "feed": {n: {"in": 4, "backlog": int(backlog)} for n in per_second if n != "-"},
               "done": {n: [1, chunks] for n in per_second if n != "-"}}
        with open(out / f"{cr._day(sec)}.jsonl", "a") as fh:
            fh.write(json.dumps(row) + "\n")


def test_a_window_sums_the_tokens_by_collection_and_by_model(tmp_path):
    _write(tmp_path, T0, 60, {"wikidata": 8000, "wikipedia": 4000})
    _write(tmp_path, T0 + 60, 60, {"wikidata": None}, model="qwen3-embedding")
    w, = cr.summarize(cr.read(T0, T0 + 119, tmp_path), minute=False)
    assert w.tokens == {"wikidata": 480_000, "wikipedia": 240_000}
    assert w.token_texts == {"wikidata": 960, "wikipedia": 960}
    assert w.token_seconds["wikidata"] == pytest.approx(54.0)
    assert w.untold == {"wikidata": 960}
    assert w.model_tokens[MODEL] == 720_000 and not w.model_tokens.get("qwen3-embedding")
    assert w.models["wikidata"] == {MODEL, "qwen3-embedding"}


def test_a_line_whose_tokens_are_not_that_shape_is_passed_over():
    gate = {"tokens": {MODEL: {"a": [5, 1, 0.1], "b": "torn", "c": [1], "d": [3, 1, 0.2, 2]},
                       "other": 7}}
    assert sorted(cr.stated_of(gate)) == [(MODEL, "a", (5, 1, 0.1, 0)), (MODEL, "d", (3, 1, 0.2, 2))]
    assert list(cr.stated_of({"tokens": []})) == [] and list(cr.stated_of({})) == []


# ---------------------------------------------------------------- a collection's row

def test_a_row_gives_tokens_a_second_a_text_and_per_request_second(tmp_path):
    _write(tmp_path, T0, 900, {"wikipedia": 8000})
    r = bench.row("wikipedia", T0, T0 + 899, out_dir=tmp_path)
    assert r.tokens_known and r.tokens == 7_200_000 and r.models == (MODEL,)
    assert r.tokens_per_s == pytest.approx(8000.0)
    assert r.tokens_per_text == pytest.approx(500.0)
    assert r.tokens_per_held_s == pytest.approx(8000 / 0.9)
    assert "; 8,000 tokens/s, 500 tokens a text, 8,889 tokens per request-second" in bench.text(r)
    d = r.to_dict()
    assert d["tokens_per_s"] == 8000.0 and d["tokens_known"] is True and d["models"] == [MODEL]


def test_a_window_with_an_answer_that_stated_none_gives_no_rate_of_tokens(tmp_path):
    _write(tmp_path, T0, 600, {"wikipedia": 8000})
    _write(tmp_path, T0 + 600, 300, {"wikipedia": None})
    r = bench.row("wikipedia", T0, T0 + 899, out_dir=tmp_path)
    assert not r.tokens_known and r.tokens_per_s is None, "a part of its tokens over the window reads low"
    assert r.tokens_per_text == pytest.approx(500.0), "over the answers that stated them"
    assert "tokens stated for 9,600 of 14,400 texts" in bench.text(r)
    assert "no rate of tokens for the whole window" in bench.text(r) and "tokens/s" not in bench.text(r)
    assert r.to_dict()["tokens_per_s"] is None


def test_a_server_that_states_none_is_said_and_a_record_from_before_too(tmp_path):
    _write(tmp_path / "untold", T0, 120, {"wikipedia": None})
    r = bench.row("wikipedia", T0, T0 + 119, out_dir=tmp_path / "untold")
    assert "tokens not stated (the encoder's server states none" in bench.text(r)
    _write(tmp_path / "before", T0, 120, {"wikipedia": 1}, tokens_key=False)
    r = bench.row("wikipedia", T0, T0 + 119, out_dir=tmp_path / "before")
    assert r.tokens == 0 and not r.tokens_known
    assert "tokens not recorded (a record written before they were counted)" in bench.text(r)


# ---------------------------------------------------------------- the whole node

def test_the_whole_node_s_row_sums_every_collection_and_names_its_encoders(tmp_path):
    _write(tmp_path, T0, 600, {"wikidata": 6000, "wikipedia": 2000})
    x = bench.whole(T0, T0 + 599, out_dir=tmp_path)
    assert x.seconds == 600 and x.tokens_known and x.tokens == 4_800_000
    assert x.tokens_per_s == pytest.approx(8000.0)
    assert x.tokens_per_busy_s == pytest.approx(8000 / 0.95)
    assert x.collections == {"wikidata": 3_600_000, "wikipedia": 1_200_000}
    assert x.models == {MODEL: 4_800_000}
    said = bench.text_whole(x)
    assert said.startswith("the whole node: 95.0% busy (compute engine) at 8,000 tokens/s, "
                           "8,421 tokens per second the card computed")
    assert f"encoders: {MODEL} 100%" in said and "collections: wikidata 75%, wikipedia 25%" in said


def test_the_whole_node_gives_no_rate_while_one_collection_s_server_states_none(tmp_path):
    _write(tmp_path, T0, 600, {"wikidata": 6000, "gutenberg": None})
    x = bench.whole(T0, T0 + 599, out_dir=tmp_path)
    assert not x.tokens_known and x.tokens_per_s is None and x.tokens_per_busy_s is None
    assert "tokens stated for 9,600 of 19,200 texts" in bench.text_whole(x)
    assert bench.text_whole(bench.whole(T0, T0 + 599, out_dir=tmp_path / "none")) == \
        "the whole node: nothing recorded in the window"


def test_the_minutes_are_sorted_by_how_many_collections_were_embedding(tmp_path):
    _write(tmp_path, T0, 600, {"wikidata": 8000})                              # 10 min, one
    _write(tmp_path, T0 + 600, 300, {"wikidata": 3000, "wikipedia": 3000})     # 5 min, two
    _write(tmp_path, T0 + 900, 300, {"wikidata": 3500, "wikipedia": 3500})     # 5 min, two
    found, left = bench.levels(T0, T0 + 1199, out_dir=tmp_path)
    one, two = found
    assert (one.collections, one.minutes, one.tokens_per_s) == (1, 10, pytest.approx(8000.0))
    assert (two.collections, two.minutes, two.tokens_per_s) == (2, 10, pytest.approx(6500.0))
    assert one.spread == (pytest.approx(8000.0),) * 3
    assert two.spread[0] == pytest.approx(6000.0) and two.spread[2] == pytest.approx(7000.0)
    assert two.spread[1] == pytest.approx(6500.0)
    assert one.busy == pytest.approx(0.95) and two.tokens_per_text == pytest.approx(203.125)
    assert two.names == {"wikidata": 10, "wikipedia": 10} and not any(left.values())
    lines = bench.text_levels(found, left)
    assert lines[1].startswith("   1: 10 min at 8,000 tokens/s (a tenth of its minutes under 8,000")
    assert "   2: 10 min at 6,500 tokens/s (a tenth of its minutes under 6,000, half under 6,500, " \
           "a tenth over 7,000), card 95% busy" in lines[2]
    assert two.to_dict()["median"] == 6500.0 and two.to_dict()["p10"] == 6000.0


def test_a_minute_that_would_say_something_else_is_left_out_and_counted(tmp_path):
    _write(tmp_path, T0, 60, {"wikidata": 8000})                               # counted
    _write(tmp_path, T0 + 60, 60, {"wikidata": 8000}, query=True)              # a person's query
    _write(tmp_path, T0 + 120, 30, {"wikidata": 8000})                         # the record is short
    _write(tmp_path, T0 + 180, 60, {"wikidata": 8000}, backlog=False)          # ran dry
    _write(tmp_path, T0 + 240, 60, {"wikidata": 8000, "gutenberg": None})      # an answer without tokens
    _write(tmp_path, T0 + 300, 60, {})                                         # nobody embedding
    found, left = bench.levels(T0, T0 + 359, out_dir=tmp_path)
    assert [(lv.collections, lv.minutes) for lv in found] == [(1, 1)]
    assert left == {"short": 1, "query": 1, "untold": 1, "dry": 1, "idle": 1}
    assert found[0].spread is None, "one minute is no spread"
    lines = bench.text_levels(found, left)
    assert "(too few minutes for a spread)" in lines[1]
    assert lines[-1] == ("  left out: 1 min the record is short of; 1 min a person's query held "
                         "the card in; 1 min an answer stated no tokens in; 1 min the collections ran dry in")


def test_requests_outside_a_collection_are_the_card_s_tokens_and_no_collection(tmp_path):
    _write(tmp_path, T0, 60, {"wikidata": 8000, "-": 1000})
    _write(tmp_path, T0 + 60, 60, {"-": 1000})
    found, left = bench.levels(T0, T0 + 119, out_dir=tmp_path)
    assert [(lv.collections, lv.tokens_per_s) for lv in found] == [(1, pytest.approx(9000.0))]
    assert left["idle"] == 1
    assert "no collection 20%" in bench.text_whole(bench.whole(T0, T0 + 119, out_dir=tmp_path))


def test_no_minute_to_count_says_which_minutes_count(tmp_path):
    _write(tmp_path, T0, 60, {"wikidata": None})
    found, left = bench.levels(T0, T0 + 59, out_dir=tmp_path)
    assert found == [] and left["untold"] == 1
    assert bench.text_levels(found, left)[0].startswith(
        "by collections embedding at once: no minute of the window is one the levels count")


# ---------------------------------------------------------------- the command

def test_the_command_prints_the_whole_node_and_its_levels(tmp_path, monkeypatch, capsys):
    _write(tmp_path, T0, 600, {"wikidata": 8000})
    _write(tmp_path, T0 + 600, 600, {"wikidata": 3000, "wikipedia": 3000})
    monkeypatch.setattr(cr, "directory", lambda: tmp_path)
    assert sched_report.main(["--throughput", "--since", str(T0), "--until", str(T0 + 1199)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("the whole node: 95.0% busy (compute engine) at 7,000 tokens/s")
    assert out[1].startswith("by collections embedding at once") and len(out) == 4
    assert sched_report.main(["--throughput", "--since", str(T0), "--until", str(T0 + 1199),
                              "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["whole"]["tokens_per_s"] == 7000.0 and got["whole"]["models"] == {MODEL: 8_400_000}
    assert [(lv["collections"], lv["minutes"], lv["tokens_per_s"]) for lv in got["levels"]] == \
        [(1, 10, 8000.0), (2, 10, 6000.0)]
    assert got["left_out"] == {"short": 0, "query": 0, "untold": 0, "dry": 0, "idle": 0}


def test_the_bench_command_s_json_carries_the_tokens(tmp_path, monkeypatch, capsys):
    _write(tmp_path, T0, 900, {"wikipedia": 8000})
    monkeypatch.setattr(cr, "directory", lambda: tmp_path)
    assert sched_report.main(["--bench", "wikipedia", "--since", str(T0),
                              "--until", str(T0 + 899), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tokens_per_s"] == 8000.0 and out["tokens_per_text"] == 500.0
    assert out["chunks_per_s"] == pytest.approx(16.0), "the chunks stay beside them"


# ---------------------------------------------------------------- the pages

def test_a_card_s_rate_is_tokens_a_second_where_every_answer_stated_them():
    now = float(T0 + 600)
    told = [{"t": T0 + i, "gates": {URL: {"served": {}, "tokens": {
        MODEL: {"wikidata": [8000, 16, 0.9], "gutenberg": [0, 0, 0.0, 16],
                "wikipedia": [4000, 16, 0.9] if i else [0, 0, 0.0, 16]}}}}}
            for i in range(600)]
    rates = collection_card._tokens_a_second(told, now)
    assert rates == {"wikidata": pytest.approx(8000.0)}, \
        "one answer without tokens, and the collection has no rate of them"
    assert collection_card._tokens_a_second([{"t": T0, "gates": {URL: "torn"}}], now) == {}


def test_the_card_says_tokens_where_known_and_chunks_where_the_server_states_none(monkeypatch):
    monkeypatch.setattr(collection_card, "_gpu_speeds", lambda: {})
    monkeypatch.setattr(collection_card, "_gpu_speed_memo",
                        {"at": 0.0, "speeds": {}, "chunks": {"wikidata": 34.2, "gutenberg": 3.0},
                         "tokens": {"wikidata": 41_200.4}})
    assert collection_card._chunk_rate("wikidata") == "41.200 tokens/s"
    assert collection_card._chunk_rate("gutenberg") == "3.0 chunks/s"
    assert collection_card._chunk_rate("pubmed") is None


def _panel(throughput) -> str:
    return web.TEMPLATES.get_template("_fragments/gpu.html").render(
        state="unset", throughput=throughput, governor=None, notes=[])


def test_the_system_page_shows_the_whole_node_and_its_levels(tmp_path):
    now = float(T0 + 3600)
    _write(tmp_path, T0, 1800, {"wikidata": 8000})
    _write(tmp_path, T0 + 1800, 1800, {"wikidata": 3000, "wikipedia": 3000})
    got = bench.shown(now, out_dir=tmp_path)
    assert got["now"].tokens_per_s == pytest.approx(6000.0) and got["embedding"] == 2
    assert [(lv.collections, lv.minutes) for lv in got["levels"]] == [(1, 30), (2, 30)]
    html = _panel(got)
    assert "<b>Embedding throughput</b>" in html and "the whole node · last 10 min" in html
    assert "<b>6.000 tokens/s</b> · 2 collections embedding · card 95 % busy · 188 tokens a text" in html
    assert "by collections embedding at once · last 24 h" in html
    assert "<td>1</td><td>30</td><td><b>8.000</b></td>" in html
    assert "<td>2</td><td>30</td><td><b>6.000</b></td>" in html
    assert 'title="wikidata 30 min, wikipedia 30 min"' in html


def test_the_system_page_says_a_server_that_states_no_tokens_and_never_a_zero(tmp_path):
    now = float(T0 + 600)
    _write(tmp_path, T0, 600, {"wikidata": None})
    html = _panel(bench.shown(now, out_dir=tmp_path))
    assert "1 collection embedding; the encoder's server states no tokens" in html
    assert "tokens/s" not in html and "by collections embedding at once" not in html


def test_the_system_page_shows_nothing_without_a_record_and_reads_it_once_a_while(tmp_path, monkeypatch):
    assert bench.shown(float(T0), out_dir=tmp_path) is None
    assert "Embedding throughput" not in _panel(None)
    _write(tmp_path, T0, 60, {"wikidata": 8000})
    reads = []
    real = cr.read
    monkeypatch.setattr(cr, "read", lambda *a, **k: reads.append(1) or real(*a, **k))
    assert bench.shown(float(T0 + 10), out_dir=tmp_path) is None, "inside the memo's time: the answer before"
    first = bench.shown(float(T0 + bench.SHOWN_TTL_S + 60), out_dir=tmp_path)
    again = bench.shown(float(T0 + bench.SHOWN_TTL_S + 65), out_dir=tmp_path)
    assert first is again and first["now"].tokens == 480_000 and len(reads) == 1
