"""THE ORDER IN WHICH THE CARD'S ROOM IS MADE (app/engines/room_order.py;
docs/notes/room-order.md §4, §5), and the incident it was built for: 2026-12-23
10:51Z, a second after the switch to query mode loaded the 35B, a corpus
embedding's load unloaded it ("last used 16.5 h ago")."""
from __future__ import annotations

import time

import pytest

from app.engines import model_evict, resident, room_order
from tests.test_model_evict import MIB, NOW, S, H, _known, _used, card  # noqa: F401,F811 — `card` is a fixture

GIB = 1 << 30
L = model_evict.Loaded


def _set(**roles: tuple[str, ...]) -> list[resident.Resident]:
    return [resident.Resident(S, m.replace("_", "-"), r[0] if isinstance(r[0], tuple) else r,
                              r[1] if isinstance(r[0], tuple) else ())
            for m, r in roles.items()]


def _plan(loaded, **kw):
    kw.setdefault("series", [])
    kw.setdefault("query", True)
    kw.setdefault("mode", "query")
    kw.setdefault("embedding", set())
    kw.setdefault("scope", set())
    kw.setdefault("current", [])
    return room_order.plan(S, loaded, **kw)


@pytest.fixture
def costs(monkeypatch):
    table: dict[str, dict[str, float]] = {}
    monkeypatch.setattr(room_order, "_table", lambda: table)
    return table


# ---- the costs ------------------------------------------------------------------------

def test_a_measured_cost_is_read_and_an_unmeasured_one_estimated(costs, monkeypatch):
    costs["m"] = {"paged": 1.119, "parked": 11.787, "cold": 18.043}
    assert room_order.bring_back("m", "paged", GIB) == (1.119, True)
    assert room_order.bring_back("m", "cold", GIB) == (18.043, True)
    assert room_order.bring_back("x", "paged", 3 * GIB) == (pytest.approx(1.0), False), "3 GiB/s"
    assert room_order.bring_back("x", "parked", 16 * GIB) == (pytest.approx(1.3), False), "16 GiB/s + 0.3 s"
    monkeypatch.setattr(room_order, "_cold_profile", lambda model: 9.4)
    assert room_order.bring_back("x", "cold", GIB) == (9.4, False), "the profile's cold start, said as estimated"


def test_the_costs_file_is_written_by_the_tool_and_read_back(tmp_path, monkeypatch):
    from tools.measure import paged_or_parked
    rows = [{"model": "vega-bge-m3", "state": "paged", "n": 40, "timed": 38, "first_output_ms_median": 1119.0},
            {"model": "vega-bge-m3", "state": "parked", "n": 7, "timed": 7, "first_output_ms_median": 11787.0},
            {"model": "vega-bge-m3", "state": "resident", "n": 161, "timed": 161,
             "first_output_ms_median": 161.0},
            {"model": "louise-chat-qwen3.6-35b-a3b", "state": "cold", "n": 32, "timed": 32,
             "first_output_ms_median": 39726.0},
            {"model": "few", "state": "cold", "n": 1, "timed": 1, "first_output_ms_median": 5.0}]
    out = tmp_path / "model_costs.json"
    paged_or_parked.write(rows, out, source="traces 2026-12-11..20")
    monkeypatch.setattr(room_order, "COSTS_FILE", out)
    room_order._costs[0] = None
    assert room_order.bring_back("vega-bge-m3", "paged", GIB) == (1.119, True)
    assert room_order.bring_back("vega-bge-m3", "parked", GIB) == (11.787, True)
    assert room_order.bring_back("louise-chat-qwen3.6-35b-a3b", "cold", GIB) == (39.726, True)
    assert room_order.bring_back("few", "cold", GIB)[1] is False, "fewer uses than the tool's minimum: unmeasured"
    assert "resident" not in out.read_text(), "a resident use costs no bring-back"


# ---- the tier, and B2 -----------------------------------------------------------------

def test_b2_a_load_that_is_no_question_s_takes_room_only_from_its_tier_and_below(costs):
    current = _set(chat=("chat",), madlad=("translation",), q=("query encoder",), enc=("encoder",))
    loaded = [L("chat", 20 * GIB, NOW - 16 * H), L("madlad", 5 * GIB, NOW - 9 * H),
              L("q", GIB, NOW - 9 * H), L("enc", GIB, NOW - H)]
    p = _plan(loaded, loading=("other-encoder",), current=current)
    assert [v.model for v in p.order] == ["enc"]
    assert {m for m, _ in p.kept} == {"chat", "madlad", "q"}
    assert "the question's path stays (B2)" in dict(p.kept)["chat"]
    p = _plan(loaded, loading=("q2",), current=current + _set(q2=("query encoder",)))
    assert {v.model for v in p.order} == {"q", "enc"}, "a query encoder's load: tier 2 and below"
    p = _plan(loaded, loading=("other-encoder",), current=current, question=True)
    assert {v.model for v in p.order} == {"chat", "madlad", "q", "enc"}, "a person's question pre-empts"
    p = _plan(loaded, loading=("other-encoder",), current=current, query=False)
    assert len(p.order) == 4 and not p.kept, "B2 binds query mode only"


# ---- the order ------------------------------------------------------------------------

def test_the_not_needed_go_first_by_greedydual_size_then_the_needed_cheapest_first(costs):
    costs.update({"chat": {"cold": 39.7}, "madlad": {"cold": 8.0}, "tts": {"cold": 10.9},
                  "a": {"cold": 16.0}, "b": {"cold": 4.0}})
    current = _set(chat=("chat",), madlad=("translation",), tts=("text to speech",))
    loaded = [L("chat", 24 * GIB, NOW - 16 * H), L("madlad", 5 * GIB, NOW), L("tts", 2 * GIB, NOW),
              L("a", 2 * GIB, NOW - H), L("b", 2 * GIB, NOW - 9 * H)]
    p = _plan(loaded, current=current, question=True)
    assert [v.model for v in p.order] == ["b", "a", "madlad", "tts", "chat"], \
        "b's 2 s/GiB before a's 8; then MADLAD 8.0 s, the TTS 10.9 s, the 35B last at 39.7 s"


def test_l_ages_what_was_used_before_it_rose(costs):
    costs.update({"old": {"cold": 16.0}, "new": {"cold": 4.0}})
    loaded = [L("old", 2 * GIB, NOW - 9 * H), L("new", 2 * GIB, NOW - 60)]
    assert [v.model for v in _plan(loaded, question=True).order] == ["new", "old"], "no rise yet: by cost/GiB"
    p = _plan(loaded, question=True, series=[(NOW - H, 10.0)])
    assert [v.model for v in p.order] == ["old", "new"], "L 10 at the new one's use: 12 against 8"


def test_l_rises_to_the_h_of_what_gave_way_and_never_falls(costs, card):
    costs.update({"a": {"cold": 16.0}})
    card({})
    p = _plan([L("a", 2 * GIB, NOW - H)], question=True)
    room_order.rise(p, p.order, series=[])
    assert room_order.inflation()[-1][1] == pytest.approx(8.0)
    room_order.gave_way([3.0])
    assert room_order.inflation()[-1][1] == pytest.approx(8.0), "never falls"


def test_a_park_comes_before_a_stop_and_a_parked_one_is_only_stopped(costs):
    loaded = [L("p", 2 * GIB, NOW - H, parks=True), L("s", 2 * GIB, NOW - 9 * H),
              L("gone", 300 * MIB, NOW - 90 * H, parks=True, parked=True)]
    assert [v.model for v in _plan(loaded, question=True).order] == ["p", "s", "gone"]


def test_a_busy_model_no_one_needs_goes_after_the_idle_and_before_the_needed(costs):
    current = _set(madlad=("translation",))
    loaded = [L("madlad", 5 * GIB, NOW), L("busy", 3 * GIB, NOW, busy=True), L("idle", GIB, NOW - H)]
    assert [v.model for v in _plan(loaded, current=current, question=True).order] == ["idle", "busy", "madlad"]


def test_needed_soon_by_mode(costs, monkeypatch):
    from app.store import config
    monkeypatch.setattr(config, "chat_model_for", lambda mode: {"query": "big", "embed": "small"}.get(mode, "c"))
    current = _set(big=("chat",), madlad=("translation",), tts=("text to speech",),
                   qa=(("query encoder",), ("pubmed",)), qb=(("query encoder",), ("gutenberg",)),
                   ra=(("reranker",), ("pubmed",)), ea=(("encoder",), ("pubmed",)), eb=(("encoder",), ("wiki",)))
    models = [r.model for r in current]
    got = room_order.needed_soon(S, models, current=current, mode="query", scope={"pubmed"})
    assert got == {"big", "madlad", "tts", "qa", "ra"}, "the last question's collections' query side only"
    got = room_order.needed_soon(S, models, current=current, mode="embed", embedding={"wiki"})
    assert got == {"eb"}, "the encoder of a collection with documents to embed"
    got = room_order.needed_soon(S, models, current=current, mode="custom", scope={"pubmed"}, embedding={"wiki"})
    assert got == {"big", "madlad", "tts", "qa", "ra", "eb"}


# ---- the incident ---------------------------------------------------------------------

def test_the_incident_of_12_23_a_corpus_load_in_query_mode_never_unloads_the_35b(card, monkeypatch, costs):
    """10:51Z: in query mode, the 35B loaded a second earlier, its last real use
    16.5 h old; gutenberg-nemo's corpus work asks room for its encoder. The 35B is
    tier 1 and the encoder tier 3 (B2): the 35B stays, and the load waits."""
    big, enc = "louise-chat-qwen3.6-35b-a3b", "vega-nemotron-3-embed-1b"
    monkeypatch.setattr(model_evict, "query_mode", lambda: True)
    r = card({big: 24_339, "rerank-bge": 1_600}, extra_mib=5_000)
    _used(louise_chat_qwen3_6_35b_a3b=16.5, rerank_bge=0.5)
    with resident._lock:
        resident._last = {(S, big): resident.Resident(S, big, ("chat",)),
                          (S, enc): resident.Resident(S, enc, ("encoder",), ("gutenberg-nemo",)),
                          (S, "rerank-bge"): resident.Resident(S, "rerank-bge", ("reranker",), ("gutenberg",))}
    _known(vega_nemotron_3_embed_1b=1_840)
    out = model_evict.make_room(S, need=1_840 * MIB, horizon=time.time(), for_what=enc, exclude=(enc,))
    assert big in r.models and r.unloaded == [], "the host takes the page: nothing is unloaded"
    assert out.fits is True and out.why == "paged", "query mode pages every load (2026-11-25, A)"
    # the host cannot take a page: nothing above the load's tier gives way, and the load waits
    monkeypatch.setattr(model_evict, "host_available", lambda: 2 * GIB)
    model_evict.reset()
    out = model_evict.make_room(S, need=1_840 * MIB, horizon=time.time(), for_what=enc, exclude=(enc,))
    assert big in r.models and r.unloaded == []
    assert out.fits is False and out.deferred and set(out.above) == {big, "rerank-bge"}
    assert "the question's path stays (B2)" in out.why


# ---- every path ------------------------------------------------------------------------

def test_no_module_but_room_order_sorts_the_models_that_give_way():
    """docs/notes/room-order.md §4.1: one decision. A sort of models by their use or their size —
    what an order of victims reads — is room_order's alone (a source scan of app/)."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    marks = ("last_used", "size_vram", "v.size", "use.get(", "-f[1]", "-a[2]")
    found = []
    for path in sorted((root / "app").rglob("*.py")):
        if path.name == "room_order.py":
            continue
        src = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(src)):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name not in ("sorted", "sort", "min", "max"):
                continue
            for kw in node.keywords:
                if kw.arg == "key" and any(m in (ast.get_source_segment(src, kw.value) or "") for m in marks):
                    found.append(f"{path.relative_to(root)}:{node.lineno}")
    assert found == [], f"models ordered outside the room's order: {found}"


def test_the_shipped_costs_are_the_tool_s_file_and_are_read(monkeypatch):
    """app/model_costs.json, measured on the node (München, 2026-12-23: 20
    costs, 11 models, 27 days of traces), is in the form the tool writes,
    and the room reads it as measured."""
    import json

    from tools.measure import paged_or_parked
    shipped = room_order.Path(room_order.__file__).resolve().parents[1] / "model_costs.json"
    raw = json.loads(shipped.read_text(encoding="utf-8"))
    assert set(raw) == {"source", "rule", "models"} and raw["models"]
    for model, states in raw["models"].items():
        assert states and set(states) <= {"paged", "parked", "cold"}, model
        for got in states.values():
            assert got["n"] >= paged_or_parked.MIN_TIMED and got["ms"] > 0, model
    monkeypatch.setattr(room_order, "COSTS_FILE", shipped)
    room_order._costs[0] = None
    model, state = next((m, s) for m, ss in raw["models"].items() for s in ss)
    assert room_order.bring_back(model, state, GIB) == (raw["models"][model][state]["ms"] / 1000, True)
