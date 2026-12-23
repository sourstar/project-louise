"""Every model Ask uses preloaded on the card — a TRIAL (operator,
2026-11-08, option A: "keep every model Ask uses resident on the card"; "The
load all is a test"; the final rule: "It applies to any collection, on demand
or all embedding preloads the model. Chat, speech, rerankers, madlad are
preloaded too, nothing is evicted only because it's idle, only if space is
claimed."; app/engines/resident.py).

The set is the system's: the chat, translation and reranking models, the
encoders of every served collection whose embed is on-demand, all or p2p,
and the speech models. PRELOADED, NOT PINNED: the reclaimer evicts the
least-recently-used model when space is claimed, so nothing here pins; a
model not loaded is loaded only when the card has room for it under the
reclaimer's line, and one evicted again soon after its load backs off. The
node's mode wins (paused or seed-only preloads nothing); nothing is unloaded
for being idle."""
from __future__ import annotations

import inspect
import json
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.engines import (
    collections as collections_mod, embeddings, gpu, llm, model_load, model_pins, resident, translate)
from app.store import config, cpu_limit, db, node_state
from app.ask import retrieval
from app.node import worker
from app.node import worker_publish
from app.node import worker_shared
from tests.test_config_tiers_embed_mode import _collection
from tests.test_model_pins import REAL_APPLIES, Runner

#: the runner's `/system` reader as shipped (the fixture replaces it)
REAL_FETCH = model_load._fetch_system
MIB = 1 << 20

SERVER = "http://localai:8080"


def _with(c, model, mode, query_model=None, reranker=None):
    recipe = collections_mod.EmbedRecipe(url=SERVER, api="vega", model=model, dtype="f16", ctx=512,
                                         query_model=query_model or model)
    rr = collections_mod.RerankRecipe(url=f"{SERVER}/v1/rerank", api="jina", model=reranker) \
        if reranker else None
    return replace(c, embed=recipe, embed_mode_default=mode, reranker=rr)


def _mode(c) -> str:
    return c.embed_mode_default


@pytest.fixture
def node(monkeypatch, tmp_path, isolated_config, config_dir):
    """A LocalAI that lists what it holds, pins and unpins, and loads on a
    warm; the node running; the chat and translation models set."""
    from app.engines import httpc
    r = Runner()
    held: set[str] = set()
    warmed: list[str] = []
    unloads: list[str] = []
    settings = {"memory_reclaimer_threshold": 0.95, "api_keys": ["sk-secret"], "p2p_token": "tok-secret"}

    def get(url, **kw):
        if url.endswith("/api/settings"):
            return SimpleNamespace(status_code=200, json=lambda: dict(settings))
        return r.get(url, **kw)
    monkeypatch.setattr(httpc, "get", get)
    monkeypatch.setattr(httpc, "put", r.put)
    pin_calls: list[str] = []
    for name in ("hold", "release", "hold_for_process", "_set"):
        real = getattr(model_pins, name)
        monkeypatch.setattr(model_pins, name,
                            lambda *a, _n=name, _r=real, **k: (pin_calls.append(_n), _r(*a, **k))[1])
    monkeypatch.setattr(model_pins, "_path", lambda: tmp_path / "state" / "model-pins.json")
    monkeypatch.setattr(model_pins, "_applies", REAL_APPLIES)
    monkeypatch.setattr(model_load, "_fetch_system", lambda server: frozenset(held))
    monkeypatch.setattr(model_load, "activity", lambda server: {m: 0.0 for m in held})
    monkeypatch.setattr(model_load, "_record", lambda c: None)    # no cold-start line from a thread

    def post(url, json=None, timeout=None, data=None, files=None, **kw):
        model = (json or {}).get("model") or (data or {}).get("model")
        if url.endswith("/backend/shutdown"):
            unloads.append(model)
            held.discard(model)
        else:
            warmed.append(model)
            held.add(model)
        return SimpleNamespace(status_code=200)
    monkeypatch.setattr(httpc, "post", post)

    def loads(name):
        def warm(*a, **k):
            warmed.append(name)
            held.add(name)
        return warm
    monkeypatch.setattr(llm, "warm", loads("louise-chat"))
    monkeypatch.setattr(translate, "warm", loads("louise-translate"))
    monkeypatch.setattr(retrieval, "_warm_reranker", lambda rr: loads(rr.model)())
    monkeypatch.setattr(embeddings, "warm_side",
                        lambda c, *, query, recipe=None: loads((recipe.query_model if query else recipe.model))())
    monkeypatch.setattr(config, "CHAT_API", "openai")
    monkeypatch.setattr(config, "CHAT_URL", SERVER)
    monkeypatch.setattr(config, "CHAT_MODEL", "louise-chat")
    monkeypatch.setattr(config, "TRANSLATE_URL", SERVER)
    monkeypatch.setattr(config, "TRANSLATE_MODEL", "louise-translate")
    monkeypatch.setattr(config, "RERANK_URL", "")
    model_load.reset()
    said: list[tuple[str, str]] = []
    monkeypatch.setattr(model_pins, "_say", lambda level, text: said.append((level, text)))
    resident.reset()
    resident.set_log(lambda level, text: said.append((level, text)))
    node_state.set_worker_state("running")
    yield SimpleNamespace(runner=r, held=held, warmed=warmed, unloads=unloads, said=said,
                          platform=config_dir / "platform.toml", settings=settings, pin_calls=pin_calls)
    resident.wait_warm(5)
    resident.reset()
    resident.set_log(model_pins.node_event)
    model_load.reset()


def _beat(served, **kw):
    out = resident.beat(served, embed_mode=kw.pop("embed_mode", _mode), **kw)
    resident.wait_warm(5)
    with model_load._lock:
        model_load._systems.clear()          # the next beat reads the runner afresh
    return out


def _card(monkeypatch, total_mib: int, used_mib: int):
    """A GPU probe answering one card, as app/engines/gpu_probe.py's GET /gpu does."""
    card = {"used": used_mib}
    monkeypatch.setattr(config, "GPU_PROBE_URL", "http://gpu-probe:8080")

    def answer(url):
        assert url == "http://gpu-probe:8080/gpu"
        return {"devices": [{"card": "card1", "pdev": "0000:03:00.0", "driver": "xe", "vendor_id": "0x8086",
                             "device_id": "0xe223", "vendor": "Intel", "name": "Arc Pro B70",
                             "vram_total": total_mib * MIB, "vram_used": card["used"] * MIB,
                             "processes": [{"pid": 7, "label": "louise-chat", "command": "llama-server",
                                            "container": "localai", "vram": card["used"] * MIB,
                                            "host": 0}]}]}
    monkeypatch.setattr(gpu, "_get_json", answer)
    return card


def _texts(node) -> str:
    return " ".join(t for _, t in node.said)


def _models(rs) -> dict[str, tuple[str, ...]]:
    return {r.model: r.roles for r in rs}


# ---- the set ---------------------------------------------------------------------

def test_the_set_is_the_question_path_s_models_by_embed_mode(tmp_path, node):
    """off: its query encoder (operator, 2026-11-09, B: it is still
    searched); on-demand, all and p2p: both encoders; every served
    collection's reranker; the chat and translation models; and the speech
    models, by default."""
    node.platform.write_text('[speech]\nstt_model = "whisper"\nvad_model = "silero"\n'
                             'tts_model = "omnivoice"\n')
    lazy = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy", reranker="rerank-bge")
    full = _with(_collection(tmp_path, "wikidata"), "vega-nemotron", "all")
    p2p = _with(_collection(tmp_path, "pubmed"), "vega-medcpt-article", "p2p",
                query_model="vega-medcpt-query", reranker="rerank-medcpt")
    off = _with(_collection(tmp_path, "wikipedia"), "vega-bge-m3", "off", reranker="rerank-bge")
    got = resident.wanted([lazy, full, p2p, off], embed_mode=_mode)
    assert _models(got) == {
        "louise-translate": ("translation",),
        "vega-4b": ("query encoder", "encoder"),
        "rerank-bge": ("reranker",),
        "vega-nemotron": ("query encoder", "encoder"),
        "vega-medcpt-query": ("query encoder",),
        "vega-medcpt-article": ("encoder",),
        "rerank-medcpt": ("reranker",),
        "louise-chat": ("chat",),
        "whisper": ("speech to text",), "silero": ("voice activity",), "omnivoice": ("text to speech",),
        "vega-bge-m3": ("query encoder",)}
    off_med = _with(_collection(tmp_path, "pubmed2"), "vega-medcpt-article2", "off", query_model="vega-medcpt-query2")
    roles = _models(resident.wanted([off_med], embed_mode=_mode))
    assert roles.get("vega-medcpt-query2") == ("query encoder",) and "vega-medcpt-article2" not in roles, \
        "embed off: the query side only"
    bge = next(r for r in got if r.model == "rerank-bge")
    assert bge.collections == ("gutenberg", "wikipedia"), "one entry, both collections named"
    assert {r.switch for r in got if r.roles[0].startswith(("speech", "voice", "text"))} == {resident.SPEECH}


def test_each_switch_off_takes_its_part_out(tmp_path, node):
    node.platform.write_text('[models]\nkeep_ask_resident = false\n[speech]\ntts_model = "omnivoice"\n')
    lazy = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    assert _models(resident.wanted([lazy], embed_mode=_mode)) == {"omnivoice": ("text to speech",)}
    node.platform.write_text('[models]\npreload_speech = false\n[speech]\ntts_model = "omnivoice"\n')
    assert "omnivoice" not in _models(resident.wanted([lazy], embed_mode=_mode))
    assert "vega-4b" in _models(resident.wanted([lazy], embed_mode=_mode))


def test_a_switch_that_is_not_a_bool_is_refused_at_load(node):
    from app.store import platform_config
    node.platform.write_text('[models]\nkeep_ask_resident = "yes"\n')
    with pytest.raises(platform_config.schedule_mod.ScheduleError, match="keep_ask_resident"):
        platform_config.load()
    assert resident.switches().error, "a broken file keeps the last reading, and says so"


def test_served_is_neither_refused_nor_paused(tmp_path, node, monkeypatch):
    a = _with(_collection(tmp_path, "a"), "vega-a", "lazy")
    b = _with(_collection(tmp_path, "b"), "vega-b", "lazy")
    refused = _with(_collection(tmp_path, "r"), "vega-r", "lazy")
    monkeypatch.setattr(worker_shared, "_live_collections", {"a": a, "b": b})     # the boot check refused r
    node_state.set_paused("b", True)
    assert [c.name for c in worker_publish._served_now([a, b, refused])] == ["a"]
    node_state.set_paused("b", False)
    assert [c.name for c in worker_publish._served_now([a, b, refused])] == ["a", "b"]


# ---- preloading -------------------------------------------------------------------

def test_a_beat_loads_what_is_missing_pins_nothing_and_says_so(tmp_path, node):
    lazy = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    node.held.add("louise-chat")
    out = _beat([lazy])
    assert sorted(node.warmed) == ["louise-translate", "vega-4b"], "the loaded one is not loaded again"
    assert out["preloads"] and set(out["warming"]) == {(SERVER, "louise-translate"), (SERVER, "vega-4b")}
    assert out["set"] == sorted({(SERVER, m) for m in ("louise-chat", "louise-translate", "vega-4b")})
    assert node.runner.puts() == [] and node.pin_calls == [], "preloaded, not pinned"
    text = _texts(node)
    assert "preloading 3 model(s) for Ask, not pinned" in text
    assert "vega-4b — query encoder, encoder (gutenberg)" in text and "loading vega-4b" in text
    node.warmed.clear()
    _beat([lazy])
    assert node.warmed == [], "loaded: nothing to do"


def test_the_set_is_never_pinned(tmp_path, node, monkeypatch):
    """"nothing is evicted only because it's idle, ONLY IF SPACE IS CLAIMED"
    (operator, 2026-11-08): a pinned model is never evicted by the
    reclaimer, so the set is not pinned — not by a beat, a mode change, a
    switch to off, a pause or a stop. app/engines/model_pins.py is the processing's."""
    c = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy", reranker="rerank-bge")
    modes = {"gutenberg": "lazy"}
    _beat([c], embed_mode=lambda c: modes[c.name])
    modes["gutenberg"] = "off"
    _beat([c], embed_mode=lambda c: modes[c.name])
    resident.forget("gutenberg")
    node_state.set_worker_state("paused")
    _beat([c])
    resident.clear()
    assert node.pin_calls == [] and node.runner.puts() == []
    assert model_pins.status()["pins"] == []
    src = inspect.getsource(resident)
    for call in ("model_pins.hold(", "model_pins.release(", "model_pins.hold_for_process(",
                 "model_pins.holding(", "model_pins.using("):
        assert call not in src, call


def test_a_mode_change_takes_effect_at_the_next_beat(tmp_path, node):
    """The Library sets pubmed to off: its document encoder no longer
    preloaded, and left loaded, its query encoder kept (operator,
    2026-11-09, B: it is still searched); back to on-demand, all or p2p:
    the document encoder loaded again once evicted."""
    c = _with(_collection(tmp_path, "pubmed"), "vega-medcpt-article", "lazy", query_model="vega-medcpt-query")
    modes = {"pubmed": "lazy"}
    _beat([c], embed_mode=lambda c: modes[c.name])
    assert {"vega-medcpt-article", "vega-medcpt-query"} <= node.held
    modes["pubmed"] = "off"
    out = _beat([c], embed_mode=lambda c: modes[c.name])
    assert (SERVER, "vega-medcpt-article") not in out["set"] and "vega-medcpt-article" in node.held, \
        "left loaded"
    assert (SERVER, "vega-medcpt-query") in out["set"], "searched still: its query encoder stays"
    assert node.unloads == []
    assert any("no longer preloaded vega-medcpt-article" in t and "left loaded until LocalAI needs the space"
               in t for _, t in node.said)
    for mode in ("all", "p2p", "lazy"):
        node.held.discard("vega-medcpt-article")           # the reclaimer took it meanwhile
        modes["pubmed"] = mode
        resident.reset()                                   # no back-off history: a fresh worker
        _beat([c], embed_mode=lambda c: modes[c.name])
        assert "vega-medcpt-article" in node.held, mode


@pytest.mark.parametrize("mode", ["paused", "seed-only"])
def test_paused_or_seed_only_preloads_nothing_and_unloads_nothing(tmp_path, node, mode):
    c = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    _beat([c])
    node_state.set_worker_state(mode)
    node.warmed.clear()
    out = _beat([c])
    assert not out["preloads"] and out["set"] == []
    assert {"vega-4b", "louise-chat"} <= node.held and node.unloads == [], "nothing unloaded either"
    node.held.clear()                                       # the operator's load evicted them
    _beat([c])
    assert node.warmed == [], "nothing loaded while the operator has the GPU"
    assert any(f"the node is {mode}" in t for _, t in node.said)
    node_state.set_worker_state("running")
    resident.reset()
    _beat([c])
    assert "vega-4b" in node.warmed


def test_acquire_only_preloads_and_a_profile_s_seed_only_does_not(tmp_path, node, monkeypatch):
    """acquire-only embeds nothing for the corpus but serves every search;
    a profile never limits a query in acquire-only (the quiet windows), and
    the stricter mode wins where a profile says seed-only or paused."""
    c = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    node_state.set_worker_state("acquire-only")
    assert _beat([c])["preloads"] and "vega-4b" in node.held
    monkeypatch.setattr(cpu_limit, "current", lambda: cpu_limit.Limit(cores=12, profile="quiet",
                                                                      mode="acquire-only"))
    assert _beat([c])["preloads"]
    monkeypatch.setattr(cpu_limit, "current", lambda: cpu_limit.Limit(cores=12, profile="quiet",
                                                                      mode="seed-only"))
    out = _beat([c])
    assert not out["preloads"] and "profile quiet" in out["why"] and out["set"] == []


def test_both_switches_off_preload_nothing(tmp_path, node):
    node.platform.write_text('[models]\nkeep_ask_resident = false\npreload_speech = false\n'
                             '[speech]\ntts_model = "omnivoice"\n')
    c = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    out = _beat([c])
    assert out["set"] == [] and node.runner.calls == [] and node.warmed == []
    assert node.said == []


def test_switched_off_while_preloaded_says_so_and_unloads_nothing(tmp_path, node):
    c = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    _beat([c])
    node.platform.write_text('[models]\nkeep_ask_resident = false\n')
    out = _beat([c])
    assert out["set"] == [] and node.unloads == [] and "vega-4b" in node.held
    assert any("keep_ask_resident = false" in t for _, t in node.said)


def test_loads_run_one_at_a_time_and_stop_on_a_pause(tmp_path, node, monkeypatch):
    """The loads run in the budget's order (2026-11-08: tier 1 first, chat
    first, so after a boot the question path is warm first and MADLAD is
    never first) — so the chat model loads first here, where the order a
    question meets its models loaded MADLAD first; the pause in the chat's
    load stops MADLAD's."""
    order: list[str] = []

    def slow(name):
        def warm(*a, **k):
            order.append(name)
            if name == "louise-chat":
                node_state.set_worker_state("paused")          # the operator takes the GPU mid-way
            node.held.add(name)
        return warm
    monkeypatch.setattr(translate, "warm", slow("louise-translate"))
    monkeypatch.setattr(llm, "warm", slow("louise-chat"))
    resident.beat([], embed_mode=_mode)
    assert resident._start_warm([], lambda: False) == [], "a second beat starts no second load"
    resident.wait_warm(5)
    assert order == ["louise-chat"], "the next load is not started once paused"


def test_a_failed_load_is_said_and_the_keeper_goes_on(tmp_path, node, monkeypatch):
    def fails(*a, **k):
        raise model_load.LoadTimeout("model loading took longer than 120 s (louise-translate)",
                                     model="louise-translate", bound_s=120.0)
    monkeypatch.setattr(translate, "warm", fails)
    _beat([])
    assert "louise-chat" in node.warmed
    assert any(level == "warn" and "louise-translate" in t and "not loaded" in t for level, t in node.said)
    node.warmed.clear()
    _beat([])
    assert not any("back-off" in t for _, t in node.said), "a failed load is no eviction"


def test_speech_models_are_loaded_with_one_request_of_their_kind(tmp_path, node):
    node.platform.write_text('[models]\nkeep_ask_resident = false\n[speech]\nstt_model = "whisper"\n'
                             'vad_model = "silero"\ntts_model = "omnivoice"\n')
    _beat([])
    assert sorted(node.warmed) == ["omnivoice", "silero", "whisper"]
    assert node.runner.puts() == []


# ---- the room check --------------------------------------------------------------

def test_the_room_check_refuses_a_warm_that_does_not_fit_and_says_it_once(tmp_path, node, monkeypatch):
    """MADLAD was 7,879 MiB on the card; the B70 is 32,656 MiB and 29,000
    used: 0.95 × 32,656 − 29,000 = 2,023 MiB under the line, so loading it
    would only make the reclaimer evict something. It waits, said once, and
    is loaded once space is given back."""
    node.held.add("louise-chat")
    card = _card(monkeypatch, 32_656, 29_000)
    with model_load._lock:
        model_load._sizes[(SERVER, "louise-translate")] = 7_879 * MIB
    for _ in range(3):
        _beat([])
    assert node.warmed == []
    waits = [t for _, t in node.said if "stays unloaded" in t]
    assert len(waits) == 1, "said once"
    assert waits[0].startswith("resident: louise-translate — translation — stays unloaded: the card has "
                               "room for it only after space is given back (needs 7,879 MiB, 2,023 MiB "
                               "free under the 0.95 line)")
    card["used"] = 20_000                                  # the operator's 35B went
    _beat([])
    assert node.warmed == ["louise-translate"]
    assert any("loading louise-translate" in t and "free under the 0.95 line" in t for _, t in node.said)
    node.held.discard("louise-translate")
    card["used"] = 31_000
    resident._track.clear()                                # an eviction long after: no back-off
    _beat([])
    assert len([t for _, t in node.said if "stays unloaded" in t]) == 2, "a new wait is said again"


def test_the_line_is_localai_s_own_threshold_and_nothing_else_of_its_settings(tmp_path, node, monkeypatch):
    node.held.add("louise-chat")
    _card(monkeypatch, 32_656, 23_000)
    with model_load._lock:
        model_load._sizes[(SERVER, "louise-translate")] = 7_879 * MIB
    node.settings["memory_reclaimer_threshold"] = 0.85     # 27,757 MiB: 4,757 free, too little
    _beat([])
    assert node.warmed == [] and any("under the 0.85 line" in t for _, t in node.said)
    assert "secret" not in _texts(node), "the settings carry api_keys: never said"
    node.settings["memory_reclaimer_threshold"] = "high"   # unreadable: the node's 0.95, 8,023 free
    resident.reset()
    _beat([])
    assert node.warmed == ["louise-translate"]
    assert resident._threshold(SERVER) == resident.DEFAULT_THRESHOLD


def test_a_model_never_seen_loaded_or_an_unread_card_is_loaded(tmp_path, node, monkeypatch):
    """The first time, its size is not known: allowed. A probe that does not
    answer decides nothing either: the load is made, as before."""
    node.held.add("louise-chat")
    _card(monkeypatch, 32_656, 32_000)
    _beat([])
    assert node.warmed == ["louise-translate"], "never seen: allowed"
    node.held.discard("louise-translate")
    node.warmed.clear()
    resident.reset()
    with model_load._lock:
        model_load._sizes[(SERVER, "louise-translate")] = 7_879 * MIB
    monkeypatch.setattr(gpu, "_get_json", lambda url: (_ for _ in ()).throw(ConnectionError("probe gone")))
    _beat([])
    assert node.warmed == ["louise-translate"], "the card unread: allowed"


def test_a_model_s_size_is_remembered_after_it_goes(monkeypatch):
    """`/system`'s `size_vram`, the largest seen, kept when the model leaves
    the card: the size the room check needs is a model's that is not loaded."""
    from app.engines import httpc
    rows = [{"id": "louise-translate", "size_vram": 7_000 * MIB, "process": {"pid": 9}}]
    monkeypatch.setattr(httpc, "get", lambda url, **kw: SimpleNamespace(
        status_code=200, json=lambda: {"loaded_models": [dict(r) for r in rows]}))
    model_load.reset()
    assert REAL_FETCH(SERVER) == frozenset({"louise-translate"})
    rows[0]["size_vram"] = 7_879 * MIB                      # its compute buffers grew
    REAL_FETCH(SERVER)
    rows[0]["size_vram"] = 7_500 * MIB
    REAL_FETCH(SERVER)
    rows.clear()                                            # evicted
    assert REAL_FETCH(SERVER) == frozenset()
    assert model_load.size_vram(SERVER, "louise-translate") == 7_879 * MIB
    assert model_load.size_vram(SERVER + "/v1/chat/completions", "louise-translate") == 7_879 * MIB
    assert model_load.size_vram(SERVER, "louise-chat") is None
    model_load.reset()


# ---- the back-off ----------------------------------------------------------------

def test_a_repeat_eviction_backs_off_10_20_40_minutes_up_to_two_hours(tmp_path, node, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(resident, "_now", lambda: clock["t"])
    node.held.add("louise-chat")

    def at(t):
        clock["t"] = float(t)
        node.warmed.clear()
        return _beat([])

    at(0)
    assert node.warmed == ["louise-translate"]
    waits = []
    t = 0.0
    for _ in range(6):
        node.held.discard("louise-translate")              # the reclaimer evicted it
        t += 120                                           # found two minutes after its load
        out = at(t)
        assert node.warmed == [] and out["backing_off"] == [(SERVER, "louise-translate")]
        wait = resident._track[(SERVER, "louise-translate")].next_try - t
        waits.append(wait)
        assert at(t + wait - 60)["backing_off"], "still backing off"
        t += wait
        at(t)
        assert node.warmed == ["louise-translate"], "loaded again once the back-off ends"
    assert waits == [600, 1200, 2400, 4800, 7200, 7200]
    said = [t for _, t in node.said if "back-off" in t]
    assert len(said) == 6, "each back-off said once"
    assert said[0].startswith("resident: louise-translate — translation — off the card again 2 min after "
                              "its load: space is claimed, so it is not loaded again for 10 min (back-off 1")
    # it stayed longer than ten minutes: an eviction then starts the count again
    t += 900
    node.held.discard("louise-translate")
    at(t)
    assert node.warmed == ["louise-translate"] and resident._track[(SERVER, "louise-translate")].strikes == 0


def test_an_eviction_of_a_model_another_caller_loaded_is_no_back_off(tmp_path, node, monkeypatch):
    """Only a load this keeper made counts: a model a search loaded and the
    reclaimer evicted is loaded at the next beat (if it fits)."""
    clock = {"t": 0.0}
    monkeypatch.setattr(resident, "_now", lambda: clock["t"])
    node.held |= {"louise-chat", "louise-translate"}
    _beat([])
    node.held.discard("louise-translate")
    clock["t"] = 60.0
    out = _beat([])
    assert out["backing_off"] == [] and node.warmed == ["louise-translate"]


def test_warm_side_loads_the_side_a_search_asks(tmp_path, monkeypatch, isolated_config):
    """`embeddings.warm_side`: the query side's model on the query side's
    URL, one text — the request a search would send first."""
    c = _with(_collection(tmp_path, "pubmed"), "vega-medcpt-article", "lazy",
              query_model="vega-medcpt-query")
    seen = []

    def ensure(url, model, warm, *, caller, max_age_s=None):
        seen.append((url, model, caller))
        return None
    monkeypatch.setattr(model_load, "ensure_loaded", ensure)
    embeddings.warm_side(c, query=True)
    embeddings.warm_side(c, query=False)
    assert seen == [(SERVER, "vega-medcpt-query", "resident query encoder (pubmed)"),
                    (SERVER, "vega-medcpt-article", "resident encoder (pubmed)")]


# ---- the worker's unload paths (amended 2026-11-08: nothing unloaded for being idle) ----

def test_neither_unload_path_unloads_a_model_a_held_collection_names(tmp_path, node):
    """"nothing is evicted only because it's idle, only if space is claimed"
    (operator, 2026-11-08): preloaded or not, an idle encoder a held
    collection names stays; a `vega-` model no held collection names goes."""
    lazy = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    off = _with(_collection(tmp_path, "wikipedia"), "vega-bge-m3", "off")
    node.held |= {"vega-4b", "vega-bge-m3", "vega-granite"}
    _beat([lazy, off])
    assert worker_publish._release_embedder(lazy) == [], "on-demand: preloaded, nothing dropped"
    assert worker_publish._release_embedder(off) == [], "off: its query encoder stays in the set"
    assert worker_publish._sweep_unheld_embedders([lazy, off]) == ["vega-granite"]
    assert {"vega-4b", "vega-bge-m3"} <= node.held and node.unloads == ["vega-granite"]
    assert node.runner.puts() == []


def test_a_switch_to_off_drops_it_from_the_set_at_once_and_unloads_nothing(tmp_path, node):
    c = _with(_collection(tmp_path, "pubmed"), "vega-4b", "lazy", reranker="rerank-bge",
              query_model="vega-4b-query")
    shared = _with(_collection(tmp_path, "gutenberg-plates"), "vega-4b-plates", "lazy")
    con = db.connect(c)
    db.apply_desired_embed_mode(con, c)
    _beat([c, shared])
    assert "vega-4b" in node.held
    entry = resident._last[(SERVER, "vega-4b")]
    scope = db.get_scope(con)
    scope["embed_mode"] = "off"                                    # the Library's switch
    db.set_scope(con, scope)
    assert worker_publish._release_embedder(c, con, reason="the switch") == ["vega-4b"]
    assert (SERVER, "vega-4b") not in resident._last, "dropped now, not at the next beat"
    assert (SERVER, "vega-4b-query") in resident._last, "its query encoder: searched still (2026-11-09)"
    assert resident.forget("gutenberg-plates") == [], "a symmetric space's one encoder is its query encoder"
    assert "vega-4b" in node.held and node.unloads == [], "and left loaded"
    assert (SERVER, "rerank-bge") in resident._last, "its reranker is not its embed's"
    assert (SERVER, "vega-4b-plates") in resident._last, "another collection's encoder stays"
    # a load behind the last beat does not make it once it was dropped
    node.held.discard("vega-4b")
    node.warmed.clear()
    resident._warm_all([entry], lambda: False)
    assert node.warmed == []
    msgs = [r[0] for r in con.execute("SELECT message FROM events WHERE stage='control'")]
    assert any("vega-4b no longer preloaded on the switch" in m for m in msgs)
    con.close()


def test_with_the_node_paused_nothing_is_preloaded_and_nothing_unloaded(tmp_path, node):
    """München, 2026-11-08: the worker sweeps embedders while paused. Paused,
    nothing is preloaded, and the sweep unloads nothing a held collection
    names — no active unload; an orphan still goes."""
    lazy = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    full = _with(_collection(tmp_path, "wikidata"), "vega-nemotron", "all")
    node.held |= {"vega-4b", "vega-nemotron", "vega-granite"}
    _beat([lazy, full])
    node_state.set_worker_state("paused")
    assert _beat([lazy, full])["set"] == []
    assert worker_publish._sweep_unheld_embedders([lazy, full]) == ["vega-granite"]
    assert {"vega-4b", "vega-nemotron"} <= node.held


def test_switched_off_nothing_is_preloaded_and_nothing_unloaded(tmp_path, node):
    node.platform.write_text('[models]\nkeep_ask_resident = false\n')
    lazy = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    node.held.add("vega-4b")
    _beat([lazy])
    assert node.runner.puts() == [] and node.warmed == []
    assert worker_publish._release_embedder(lazy) == [] and worker_publish._sweep_unheld_embedders([lazy]) == []
    assert node.unloads == [] and "vega-4b" in node.held


def test_the_keeper_beats_at_once_reads_the_library_s_mode_and_forgets_at_stop(tmp_path, node,
                                                                               monkeypatch):
    c = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "all", query_model="vega-4b-query")
    con = db.connect(c)
    scope = db.get_scope(con)
    scope["embed_mode"] = "off"                                    # the Library's override
    db.set_scope(con, scope)
    con.close()
    monkeypatch.setattr(worker.collections_mod, "load_all", lambda: [c])
    monkeypatch.setattr(worker_shared, "_live_collections", {"gutenberg": c})
    beats: list[float] = []
    set_at_beat: list[set] = []

    class Stop:
        def wait(self, s):
            beats.append(s)
            set_at_beat.append(set(resident._last))
            return True

        def is_set(self):
            return bool(beats)
    monkeypatch.setattr(worker_shared, "_stop", Stop())
    worker_publish._resident_keeper()
    resident.wait_warm(5)
    assert (SERVER, "vega-4b") not in set_at_beat[0], "the Library's off, not the file's all"
    assert (SERVER, "vega-4b-query") in set_at_beat[0], "off: its query encoder, searched still"
    assert (SERVER, "louise-chat") in set_at_beat[0], "the first beat ran before the first wait"
    assert resident._last == {}, "forgotten at stop"
    assert node.runner.puts() == [], "nothing pinned, nothing to give back"


def test_node_resident_show(tmp_path, node, monkeypatch):
    c = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    monkeypatch.setattr(resident, "served_now", lambda: ([c], {"wikipedia": "paused (`node pause`)"}))
    node.held.add("louise-chat")
    _beat([c])
    with model_load._lock:
        model_load._sizes[(SERVER, "louise-chat")] = 5_791 * MIB
    out = resident.show()
    assert out["switches"] == {"keep_ask_resident": True, "preload_speech": True}
    assert out["mode"] == "running" and out["preloads"] is True
    assert "preloaded, not pinned" in out["rule"]
    rows = {r["model"]: r for r in out["models"]}
    assert rows["louise-chat"]["loaded"] is True and rows["louise-chat"]["size_mib"] == 5_791
    assert rows["louise-chat"]["pinned"] is False and rows["louise-chat"]["holders"] == []
    assert rows["vega-4b"]["collections"] == ["gutenberg"] and rows["vega-4b"]["size_mib"] is None
    assert out["not_served"] == {"wikipedia": "paused (`node pause`)"}


# ---- the budget (2026-11-08: the set itself was larger than the card holds) ----------
#
# Measured by the node, 03:25: every collection on on-demand, every encoder
# preloaded — 11 models, 28.3–28.5 GB on the 32.7 GB B70 — and the compute
# buffers took the card past the reclaimer's 0.95 line: chat, silero,
# omnivoice and vega-medcpt-query evicted while idle. The room check passed
# each load; the SET did not fit. So the set is fitted to threshold × total −
# a MEASURED working margin, by priority, and the rest loads on demand.

def _system(monkeypatch, node, sizes_mib: dict[str, int]):
    """LocalAI's `/system` as it is: every model it holds, with its backend's
    pid and `size_vram` (0 for one on the CPU) — read by the real reader."""
    from app.engines import httpc
    inner = httpc.get
    pids: dict[str, int] = {}
    monkeypatch.setattr(model_load, "_fetch_system", REAL_FETCH)

    def get(url, **kw):
        if url.endswith("/system"):
            rows = [{"id": m, "size_vram": sizes_mib.get(m, 0) * MIB,
                     "process": {"pid": pids.setdefault(m, 100 + len(pids))}} for m in sorted(node.held)]
            return SimpleNamespace(status_code=200, json=lambda: {"loaded_models": rows})
        return inner(url, **kw)
    monkeypatch.setattr(httpc, "get", get)


def _a_minute_a_reading(monkeypatch) -> None:
    """Each `/system` reading comes a minute after the one before, as one
    beat after another: a model read twice at the same bytes has held them
    for AT_REST_S (`model_load.steady_vram`)."""
    clock = {"t": 0.0}

    def tick() -> float:
        clock["t"] += 60.0
        return clock["t"]
    monkeypatch.setattr(model_load, "_rest_clock", tick)


def _known(**sizes_mib: int) -> None:
    """Sizes this process remembers (`model_load.size_vram`), as after each
    model was seen loaded once."""
    with model_load._lock:
        for m, v in sizes_mib.items():
            model_load._sizes[(SERVER, m.replace("_", "-"))] = v * MIB


def _r(model, *roles, collections=()):
    return resident.Resident(SERVER, model, tuple(roles), tuple(collections))


def test_the_margin_is_measured_persisted_and_the_default_before_any_measurement(tmp_path, node, monkeypatch):
    """The card's count minus what LocalAI's models hold (`size_vram`), its
    peak over the last 6 h, in state/resident-budget.json so a restart keeps
    it; 3.0 GiB while nothing is measured in the window; no sample while the
    keeper's own load runs."""
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(resident, "_wall", lambda: clock["t"])
    assert resident.read_memory().margin(clock["t"]) == (resident.DEFAULT_MARGIN, False)
    assert resident.DEFAULT_MARGIN == 3_072 * MIB, "the night: 31.36 GB read − 28.4 GB at rest"
    node.held |= {"louise-chat", "louise-translate"}
    _system(monkeypatch, node, {"louise-chat": 5_791, "louise-translate": 7_879})
    card = _card(monkeypatch, 32_656, 5_791 + 7_879 + 300)          # 300 MiB no model holds
    _beat([])
    mem = resident.read_memory()
    assert resident.memory_path() == config.louise_root() / "state" / "resident-budget.json"
    assert mem.margin(clock["t"]) == (300 * MIB, True)
    assert mem.total == 32_656 * MIB
    assert mem.sizes == {(SERVER, "louise-chat"): 5_791 * MIB, (SERVER, "louise-translate"): 7_879 * MIB}
    resident.reset()                                                 # a restart: the file, not the process
    model_load.reset()
    assert resident._plan_now([_r("louise-chat", "chat")]).margin == 300 * MIB
    # the peak of the window: a lower sample later keeps it, a higher one raises it
    clock["t"] += 1_200
    card["used"] = 5_791 + 7_879 + 120
    _beat([])
    assert resident.read_memory().margin(clock["t"]) == (300 * MIB, True)
    clock["t"] += 1_200
    card["used"] = 5_791 + 7_879 + 1_900                             # a search's load, not yet listed
    _beat([])
    assert resident.read_memory().margin(clock["t"]) == (1_900 * MIB, True)
    # the keeper's own load is in the budget already: no sample while it runs
    clock["t"] += 1_200
    card["used"] = 5_791 + 7_879 + 6_000
    monkeypatch.setattr(resident, "_warm_thread", SimpleNamespace(is_alive=lambda: True))
    resident.beat([], embed_mode=_mode)
    monkeypatch.setattr(resident, "_warm_thread", None)
    assert resident.read_memory().margin(clock["t"]) == (1_900 * MIB, True)
    # past the window, nothing measured: the default again
    clock["t"] += resident.MARGIN_WINDOW_S + 1
    monkeypatch.setattr(gpu, "_get_json", lambda url: (_ for _ in ()).throw(ConnectionError("probe gone")))
    _beat([])
    mem = resident.read_memory()
    assert mem.margin(clock["t"]) == (resident.DEFAULT_MARGIN, False) and mem.peaks == {}
    assert mem.total == 32_656 * MIB, "the card's total is kept: an unread probe stops the samples only"


def test_a_runner_that_gives_no_sizes_gives_no_sample(tmp_path, node, monkeypatch):
    """The margin is what no loaded model holds; without LocalAI's sizes it
    cannot be told, and the default stands."""
    node.held.add("louise-chat")
    _card(monkeypatch, 32_656, 20_000)                               # the fixture's runner: ids only
    _beat([])
    assert resident.read_memory().peaks == {}
    assert resident._plan_now([_r("louise-chat", "chat")]).margin == resident.DEFAULT_MARGIN


def test_the_order_is_tier_then_recency_then_size_and_tier_one_is_never_pushed_out():
    """chat, MADLAD, TTS, the rerankers, then STT and VAD (operator,
    2026-11-09: docs/notes/ask-card-workflow.md spec 1); query encoders; the
    document encoders that differ from their query encoder.
    Within a tier the most recently used first, the never used after them,
    smaller first. First-fit: a lower tier only takes what the ones above
    left; one on the CPU costs nothing and always fits."""
    now = 1_800_000_000.0
    want = [_r("louise-translate", "translation"),
            _r("vega-4b", "query encoder", "encoder", collections=("gutenberg",)),
            _r("vega-medcpt-query", "query encoder", collections=("pubmed",)),
            _r("vega-medcpt-article", "encoder", collections=("pubmed",)),
            _r("vega-bge-m3", "query encoder", "encoder", collections=("wikipedia",)),
            _r("vega-tiny", "query encoder", collections=("eurlex",)),
            _r("rerank-bge", "reranker"), _r("rerank-medcpt", "reranker"),
            _r("louise-chat", "chat"),
            _r("whisper", "speech to text"), _r("silero", "voice activity"), _r("omnivoice", "text to speech")]
    mib = {"louise-translate": 7_879, "vega-4b": 9_900, "vega-medcpt-query": 400, "vega-medcpt-article": 400,
           "vega-bge-m3": 1_200, "vega-tiny": 300, "rerank-bge": 1_664, "rerank-medcpt": 800,
           "louise-chat": 7_441, "whisper": 1_500, "silero": 0, "omnivoice": 2_000}
    mem = resident.Memory(sizes={(SERVER, m): v * MIB for m, v in mib.items()}, total=32_656 * MIB)
    used = {(SERVER, "vega-4b"): now - 3_600, (SERVER, "vega-bge-m3"): now - 600,
            (SERVER, "louise-translate"): now - 60}                   # recent, and still last
    tier1 = 7_441 + 7_879 + 2_000 + 1_500
    # the budget: tier 1, vega-bge-m3, and 500 MiB more (the rerankers are tier 2: room-order.md §4.2)
    margin = int(0.95 * 32_656 * MIB) - (tier1 + 1_200 + 500) * MIB - resident.CONTEXT_RESERVE
    mem.peaks[int(now // resident.MARGIN_BUCKET_S * resident.MARGIN_BUCKET_S)] = margin
    p = resident.plan(want, mem, threshold=0.95, used=used, now=now)
    assert [x.resident.model for x in p.placed] == [
        "louise-chat", "louise-translate", "omnivoice", "whisper", "silero",
        "vega-bge-m3", "vega-4b", "vega-tiny", "vega-medcpt-query", "rerank-medcpt", "rerank-bge",
        "vega-medcpt-article"]
    assert [x.tier for x in p.placed] == [1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2, 3]
    fits = {x.resident.model: x.fits for x in p.placed}
    assert all(fits[m] for m in ("louise-chat", "louise-translate", "omnivoice",
                                 "whisper", "silero")), "tier 1 first: nothing below displaces it"
    assert fits["vega-bge-m3"] and not fits["vega-4b"], "the recently used 4B does not fit"
    assert fits["vega-tiny"] and fits["vega-medcpt-query"] is False, "first-fit: 300 of the 500 left"
    assert not fits["rerank-medcpt"] and not fits["rerank-bge"], "tier 2: the rerankers after the query encoders"
    assert not fits["vega-medcpt-article"]
    four_b = next(x for x in p.placed if x.resident.model == "vega-4b")
    assert four_b.detail.startswith("rank 7 of 12, tier 2 of 3: query encoders and rerankers, last used 1 h "
                                    "ago, the least recently used of its tier; the models placed above it take")
    assert four_b.why == f"not preloaded — {p.says()}; {four_b.detail}"
    # the 4B used most recently of all: still never above tier 1
    used[(SERVER, "vega-4b")] = now
    p = resident.plan(want, mem, threshold=0.95, used=used, now=now)
    assert [x.resident.model for x in p.placed][:6] == [
        "louise-chat", "louise-translate", "omnivoice", "whisper", "silero", "vega-4b"]
    assert all(x.fits for x in p.placed if x.tier == 1)
    # the CPU's model costs nothing: in, however full the card
    mem.peaks = {k: int(0.95 * 32_656 * MIB) for k in mem.peaks}       # a margin of the whole line
    p = resident.plan(want, mem, threshold=0.95, used=used, now=now)
    assert [x.resident.model for x in p.placed if x.fits] == ["silero"]
    # never seen: counted at the median of the set's known sizes
    del mem.sizes[(SERVER, "vega-medcpt-query")]
    mem.peaks = {}
    p = resident.plan(want, mem, threshold=0.95, used=used, now=now)
    q = next(x for x in p.placed if x.resident.model == "vega-medcpt-query")
    assert q.size is None and q.counted == p.median and p.median == (1_500 + 1_664) * MIB // 2


def test_a_set_larger_than_the_budget_preloads_only_the_top_part_and_says_so_once(tmp_path, node, monkeypatch):
    g = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy", reranker="rerank-bge")
    pm = _with(_collection(tmp_path, "pubmed"), "vega-medcpt-article", "lazy", query_model="vega-medcpt-query")
    _known(louise_chat=6_000, rerank_bge=1_600, vega_4b=18_000, vega_medcpt_query=1_100,
           vega_medcpt_article=11_000, louise_translate=7_900)
    node_state.touch_encoder(SERVER, "vega-medcpt-query", now=resident._wall() - 120)
    node_state.touch_encoder(SERVER, "vega-4b", now=resident._wall() - 3_600)
    _system(monkeypatch, node, {})
    _card(monkeypatch, 32_656, 1_000)                                # nothing loaded; 1,000 MiB elsewhere
    out = _beat([g, pm])
    assert sorted(node.warmed) == ["louise-chat", "louise-translate", "rerank-bge", "vega-medcpt-query"]
    assert out["out_of_budget"] == [(SERVER, "vega-4b"), (SERVER, "vega-medcpt-article")]
    assert out["budget"] // MIB == 26_761, "0.95 × 32,656 − 1,000 measured − the shared context budget 3,262"
    fell = [t for _, t in node.said if "not preloaded —" in t]
    assert len(fell) == 1
    assert fell[0].startswith("resident: not preloaded — the budget is 26,761 MiB for weights (the 0.95 line "
                              "31,023 MiB − growth 1,000 MiB, measured over 6 h − the shared context budget "
                              "3,262 MiB, its floor: no on-demand context is known): ")
    assert ("vega-medcpt-article — encoder (pubmed) — rank 6 of 6, tier 3 of 3: document encoders and every other "
            "model, never used here; the models placed above it take 16,600 MiB and it needs 11,000 MiB — loaded at its "
            "first request, then left to the reclaimer's LRU") in fell[0]
    assert "vega-4b — query encoder, encoder (gutenberg) — rank 4 of 6, tier 2 of 3: query encoders and rerankers" in fell[0]
    node.warmed.clear()
    _beat([g, pm])
    assert node.warmed == [] and len([t for _, t in node.said if "not preloaded —" in t]) == 1, "said once"
    # the plan is made again before each load: one out of the budget is not loaded behind a beat
    resident._warm_all([resident._last[(SERVER, "vega-medcpt-article")]], lambda: False)
    assert node.warmed == []
    # room again (gutenberg no longer served, its reranker with it): back in, said, and loaded
    _beat([pm])
    assert "vega-medcpt-article" in node.warmed
    assert any("back in the budget" in t and "vega-medcpt-article" in t for _, t in node.said)


def test_the_budget_never_unloads_anything(tmp_path, node, monkeypatch):
    """"nothing is evicted only because it's idle, only if space is claimed":
    a set loaded beyond the budget stays loaded; the budget decides only what
    is preloaded."""
    g = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy", reranker="rerank-bge")
    sizes = {"louise-chat": 6_000, "rerank-bge": 1_600, "vega-4b": 18_000, "louise-translate": 7_900}
    node.held |= set(sizes)
    _system(monkeypatch, node, sizes)
    _card(monkeypatch, 32_656, sum(sizes.values()) + 500)
    out = _beat([g])
    assert (SERVER, "vega-4b") in out["out_of_budget"]
    assert node.unloads == [] and set(sizes) <= node.held and node.warmed == []
    assert node.pin_calls == [] and node.runner.puts() == []
    src = inspect.getsource(resident)
    assert "model_load.unload(" not in src and "backend/shutdown" not in src


def test_a_model_out_of_the_budget_is_loaded_at_its_first_request(tmp_path, node, monkeypatch):
    """Not preloaded is not refused: the request's own warm loads it, as an
    `off` collection's encoder is, and the next beat leaves it there."""
    _known(louise_chat=6_000, louise_translate=7_900)
    _system(monkeypatch, node, {"louise-chat": 6_000, "louise-translate": 7_900})
    card = _card(monkeypatch, 32_656, 20_000)                        # 20,000 MiB no model holds
    out = _beat([])
    assert out["out_of_budget"] == [(SERVER, "louise-translate")] and node.warmed == ["louise-chat"]
    card["used"] = 6_000 + 7_900
    model_load.ensure_loaded(SERVER, "louise-translate", lambda bound_s: node.held.add("louise-translate"),
                             caller="translation", max_age_s=0.0)
    assert "louise-translate" in node.held
    node.warmed.clear()
    _beat([])
    assert "louise-translate" in node.held and node.unloads == [] and node.warmed == []


def test_a_back_off_names_the_model_s_tier(tmp_path, node, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(resident, "_now", lambda: clock["t"])
    node.held.add("louise-translate")
    _beat([])
    node.held.discard("louise-chat")                                 # the reclaimer evicted it
    clock["t"] = 60.0
    _beat([])
    said = [t for _, t in node.said if "back-off" in t]
    assert len(said) == 1 and said[0].startswith("resident: louise-chat — chat — off the card again")
    assert said[0].endswith("(back-off 1, at most 2 h; tier 1 of 3: chat, translation and speech)")


def test_the_translation_model_s_use_is_recorded_where_the_encoders_are(tmp_path, node, monkeypatch):
    """MADLAD's recency, from the request: the encoders' row (node_state
    `encoder_use`), local, nothing new drawn from the network."""
    monkeypatch.setattr(translate, "shape", lambda timeout=10.0: translate.SHAPE_BATCH)
    monkeypatch.setattr(translate, "_completion",
                        lambda request, timeout, headers=None, max_tokens=None:
                        {"translations": [f"{it['to']}:{it['text']}" for it in request["items"]]})
    translate.reset()
    assert (SERVER, "louise-translate") not in node_state.encoder_last_used()
    assert translate.translate([("castle", "de")]) == ["de:castle"]
    assert (SERVER, "louise-translate") in node_state.encoder_last_used()
    p = resident._plan_now([_r("louise-translate", "translation")])
    assert p.placed[0].last_used is not None


def test_node_resident_show_the_budget(tmp_path, node, monkeypatch):
    """Per model its rank, tier, size, what the budget counts, in the budget
    or not and why; the line, the margin (measured or the default) and the
    budget. Read from the worker's file; nothing written."""
    g = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy", reranker="rerank-bge")
    monkeypatch.setattr(resident, "served_now", lambda: ([g], {}))
    _card(monkeypatch, 32_656, 1_000)
    out = resident.show()
    assert out["budget"]["margin"] == "the default 3,072 MiB: nothing measured in the last 6 h"
    assert out["budget"]["line_mib"] == 31_023 and out["budget"]["budget_mib"] == 24_689, \
        "the line − the default growth 3,072 − the shared context budget 3,262"
    assert out["budget"]["context_budget_mib"] == 3_262 and out["budget"]["contexts_mib"] == {}
    assert out["budget"]["penalty_mib"] == 0 and out["budget"]["penalty"].startswith("none")
    assert not resident.memory_path().exists(), "show writes nothing"
    _known(louise_chat=6_000, rerank_bge=1_600, vega_4b=18_000, louise_translate=7_900)
    _system(monkeypatch, node, {})
    _beat([g])
    model_load.reset()                                               # the command's own process
    out = resident.show()
    b = out["budget"]
    assert b["margin_mib"] == 1_000 and b["margin"].startswith("measured: the peak of 1 sample period(s)")
    assert b["budget_mib"] == 26_761 and b["taken_mib"] == 6_000 + 7_900 + 1_600
    assert b["says"] == ("the budget is 26,761 MiB for weights (the 0.95 line 31,023 MiB − growth 1,000 MiB, "
                         "measured over 6 h − the shared context budget 3,262 MiB, its floor: no on-demand "
                         "context is known)")
    rows = out["models"]
    assert [(r["rank"], r["model"], r["tier"], r["size_mib"], r["in_budget"]) for r in rows] == [
        (1, "louise-chat", 1, 6_000, True), (2, "louise-translate", 1, 7_900, True),
        (3, "vega-4b", 2, 18_000, False), (4, "rerank-bge", 2, 1_600, True)]
    assert rows[0]["why"] == "in the budget: 6,000 of 26,761 MiB taken with it"
    assert rows[2]["why"].startswith("not preloaded — the budget is 26,761 MiB")
    assert rows[2]["counted_mib"] == 18_000 and rows[2]["tier_says"] == "query encoders and rerankers"


def test_a_beat_s_reads_do_not_grow_with_the_set(tmp_path, node, monkeypatch):
    """A COST test (docs/notes/scheduling.md §6, 7): with the set loaded, a
    beat reads the probe once, LocalAI's settings once per server, `/system`
    three times per server (the TTL'd check, and the margin's two around the
    card) — for two collections as for twenty."""
    from app.engines import httpc
    counts: dict[int, dict[str, int]] = {}
    plain = httpc.get                                                # the fixture's runner
    for n in (2, 20):
        monkeypatch.setattr(httpc, "get", plain)
        cs = [_with(_collection(tmp_path, f"c{n}-{i}"), f"vega-{n}-{i}", "lazy") for i in range(n)]
        sizes = {f"vega-{n}-{i}": 100 for i in range(n)} | {"louise-chat": 6_000, "louise-translate": 7_900}
        node.held |= set(sizes)
        _system(monkeypatch, node, sizes)
        _card(monkeypatch, 32_656, sum(sizes.values()) + 200)
        _beat(cs)                                                    # the sizes seen, the file written
        seen: dict[str, int] = {}

        def count(what: str) -> None:
            seen[what] = seen.get(what, 0) + 1
        get, probe = httpc.get, gpu._get_json
        monkeypatch.setattr(httpc, "get", lambda url, _g=get, **kw: (count(url.rsplit("/", 1)[1]),
                                                                    _g(url, **kw))[1])
        monkeypatch.setattr(gpu, "_get_json", lambda url, _p=probe: (count("gpu"), _p(url))[1])
        out = _beat(cs)
        assert out["warming"] == [] and out["out_of_budget"] == []
        counts[n] = seen
    assert counts[2] == counts[20] == {"system": 3, "gpu": 1, "settings": 1}


def test_the_margin_is_the_growth_over_the_at_rest_sizes(tmp_path, node, monkeypatch):
    """The budget counts each model AT REST — the fewest bytes seen, as its
    load left it — and the margin is what the card holds beyond the at-rest
    sizes of what is loaded: a request's compute buffers, a load in flight.
    Counted against the LARGEST sizes, the growth hid inside them and the
    margin read ~0 (the first build of this budget)."""
    sizes = {"louise-chat": 6_000, "louise-translate": 7_900}
    node.held |= set(sizes)
    _system(monkeypatch, node, sizes)
    card = _card(monkeypatch, 32_656, 13_900)                         # at rest: nothing beyond them
    _beat([])
    mem = resident.read_memory()
    assert mem.rest == {(SERVER, "louise-chat"): 6_000 * MIB, (SERVER, "louise-translate"): 7_900 * MIB}
    assert mem.margin(resident._wall()) == (0, True)
    sizes["louise-chat"] = 8_500                                      # a question grew the chat's buffers
    card["used"] = 8_500 + 7_900
    _beat([])
    mem = resident.read_memory()
    assert mem.sizes[(SERVER, "louise-chat")] == 8_500 * MIB, "the largest, for the room check"
    assert mem.rest[(SERVER, "louise-chat")] == 6_000 * MIB, "at rest, for the budget"
    assert mem.margin(resident._wall()) == (2_500 * MIB, True), "the growth is the margin"
    p = resident._plan_now([_r("louise-chat", "chat")])
    assert p.placed[0].counted == 6_000 * MIB and p.placed[0].largest == 8_500 * MIB


def test_after_a_resume_the_card_settles_before_the_margin_is_sampled(tmp_path, node, monkeypatch):
    """2026-11-23: phase 4's exit emptied the card, resumed the node and
    reloaded the live set; 9 s after its 35B container exited, the first beat
    read a margin of 16,759 MiB, the budget fell to 14,262 MiB for 6 h. For
    SETTLE_S after a resume no sample is taken; the sizes are still read."""
    sizes = {"louise-chat": 6_000}
    node.held |= set(sizes)
    _system(monkeypatch, node, sizes)
    card = _card(monkeypatch, 32_656, 6_000)
    _beat([])
    assert resident.read_memory().margin(resident._wall()) == (0, True)
    node_state.set_worker_state("paused", by="louise node pause (phase 4)")
    node_state.set_worker_state("running", by="louise node resume (phase 4's exit)")
    assert resident._settling()
    card["used"] = 6_000 + 16_759                                      # what the window left on the card
    _beat([])
    mem = resident.read_memory()
    assert mem.margin(resident._wall()) == (0, True), "the window's leftovers are not the margin"
    assert mem.rest[(SERVER, "louise-chat")] == 6_000 * MIB, "the sizes are still read"
    assert not resident._settling(time.time() + resident.SETTLE_S), "settled one bucket later"
    monkeypatch.setattr(resident, "SETTLE_S", 0.0)
    card["used"] = 6_000 + 1_200                                       # settled: a question's growth
    _beat([])
    assert resident.read_memory().margin(resident._wall()) == (1_200 * MIB, True)
    node_state.set_worker_state("running", by="a write that changes nothing")
    assert not resident._settling(), "running after running is no resume"

def test_the_night_s_set_drops_its_lowest_tier_and_keeps_the_rest():
    """2026-11-08, 03:25: 11 models, ~28.4 GB at rest on the B70 (32,656 MiB,
    the 0.95 line 31,023 MiB). With the default margin, 3.0 GiB of growth,
    the lowest tier goes and everything else stays."""
    now = 1_800_000_000.0
    mib = {"louise-chat": 7_441, "rerank-bge": 1_664, "rerank-medcpt": 700, "omnivoice": 1_900,
           "whisper": 1_100, "silero": 0, "vega-4b": 5_616, "vega-bge-m3": 1_200, "vega-medcpt-query": 450,
           "vega-medcpt-article": 450, "louise-translate": 7_879}
    assert sum(mib.values()) == 28_400
    want = [_r("louise-translate", "translation"), _r("vega-4b", "query encoder", "encoder"),
            _r("vega-bge-m3", "query encoder", "encoder"), _r("vega-medcpt-query", "query encoder"),
            _r("vega-medcpt-article", "encoder"), _r("rerank-bge", "reranker"), _r("rerank-medcpt", "reranker"),
            _r("louise-chat", "chat"), _r("whisper", "speech to text"), _r("silero", "voice activity"),
            _r("omnivoice", "text to speech")]
    mem = resident.Memory(sizes={(SERVER, m): v * MIB for m, v in mib.items()},
                          rest={(SERVER, m): v * MIB for m, v in mib.items() if v}, total=32_656 * MIB)
    p = resident.plan(want, mem, threshold=0.95, used={}, now=now)
    # the default growth (3,072 MiB) and the shared context budget (3,262 MiB) are both
    # kept: 24,689 MiB for weights, and the first model that does not fit, by priority,
    # is the 4B query encoder
    assert not p.measured and p.margin == 3_072 * MIB and p.budget // MIB == 24_689
    assert [x.resident.model for x in p.placed if not x.fits] == ["vega-4b"]
    assert p.placed[0].resident.model == "louise-chat"


def test_an_eviction_shrinks_the_budget_and_the_penalty_halves_every_two_hours(tmp_path, node, monkeypatch):
    """THE FEEDBACK (AIMD, RFC 5681's shape): a beat can miss a 500 ms spike
    the reclaimer sees, so the reclaimer's eviction of a preloaded model —
    off the card again within 10 min of its load — adds that model's at-rest
    size to a penalty on the margin at once; the penalty halves after each
    2 h without another. Kept in the file, said, and shown."""
    clock = {"mono": 0.0}
    wall = {"t": 1_800_000_000.0}
    monkeypatch.setattr(resident, "_now", lambda: clock["mono"])
    monkeypatch.setattr(resident, "_wall", lambda: wall["t"])
    sizes = {"louise-chat": 6_000, "louise-translate": 7_900}
    _system(monkeypatch, node, sizes)
    card = _card(monkeypatch, 32_656, 1_000)
    _beat([])                                                         # both loaded by the keeper
    assert {"louise-chat", "louise-translate"} <= node.held
    _beat([])                                                         # their at-rest sizes seen
    assert resident.read_memory().penalty == 0
    node.held.discard("louise-translate")                             # the reclaimer took it
    clock["mono"] += 180
    card["used"] = 6_000 + 1_000
    out = _beat([])
    mem = resident.read_memory()
    assert mem.penalty == 7_900 * MIB and mem.penalty_at == wall["t"]
    said = [t for _, t in node.said if "the budget shrank by" in t]
    assert said == ["resident: the budget shrank by 7,900 MiB: louise-translate was evicted 3 min after its "
                    "load (tier 1 of 3: chat, translation and speech) — the penalty on the margin is 7,900 MiB, halved after "
                    "each 2 h without another such eviction"]
    assert out["budget"] == int(0.95 * 32_656 * MIB) - 1_000 * MIB - resident.CONTEXT_RESERVE - 7_900 * MIB
    assert resident._plan_now([_r("louise-chat", "chat")]).says().endswith("− 7,900 MiB for evictions)")
    resident.reset()                                                  # a restart keeps it
    assert resident._plan_now([_r("louise-chat", "chat")]).penalty == 7_900 * MIB
    wall["t"] += 2 * 3600
    assert resident._plan_now([_r("louise-chat", "chat")]).penalty == 3_950 * MIB
    wall["t"] += 2 * 3600
    assert resident._plan_now([_r("louise-chat", "chat")]).penalty == 1_975 * MIB
    # another eviction adds to what is left of it, and starts the halving again
    node.held.discard("louise-chat")
    clock["mono"] += 60
    _beat([])                                                         # the keeper loads it again
    assert "louise-chat" in node.held
    node.held.discard("louise-chat")                                  # and the reclaimer takes it again
    clock["mono"] += 60
    _beat([])
    mem = resident.read_memory()
    assert mem.penalty == (1_975 + 6_000) * MIB and mem.penalty_at == wall["t"]
    monkeypatch.setattr(resident, "served_now", lambda: ([], {}))
    shown = resident.show()["budget"]
    assert shown["penalty_mib"] == 7_975 and "halved after each 2 h without another" in shown["penalty"]


def test_the_loads_run_in_priority_order_chat_first(tmp_path, node, monkeypatch):
    """After a boot the question path is warm first: tier 1 in its order
    (chat, MADLAD, TTS, then the CPU's speech), then tier 2 (the query
    encoders, then the rerankers: room-order.md §4.2), the document encoders — whatever the order a question meets
    them."""
    node.platform.write_text('[speech]\nstt_model = "whisper"\nvad_model = "silero"\n'
                             'tts_model = "omnivoice"\n')
    pm = _with(_collection(tmp_path, "pubmed"), "vega-medcpt-article", "lazy", query_model="vega-medcpt-query",
               reranker="rerank-medcpt")
    _beat([pm])
    assert node.warmed == ["louise-chat", "louise-translate", "omnivoice", "whisper", "silero",
                           "vega-medcpt-query", "rerank-medcpt", "vega-medcpt-article"]


def test_a_model_partly_off_the_card_is_not_at_rest_and_the_old_margin_goes(tmp_path, node, monkeypatch):
    """München, 2026-11-09: xe moved an overcommitted card's buffers to host
    RAM and `size_vram` read what was left — Nemotron 31 of 4,404 MiB, MADLAD
    2,671 of 8,005, omnivoice 1,003 of 2,676 — taken as their AT-REST sizes.
    The budget (12,460 MiB) then held MADLAD beside chat, and the margin read
    the missing bytes as 12.5–17.5 GB of growth. A reading under half the
    largest is no rest; the file's are dropped, and its old margin with them."""
    assert resident.REST_FLOOR == model_load.REST_FLOOR
    real = {"louise-chat": (5_790, 7_288), "omnivoice": (1_003, 2_676), "vega-nemotron": (31, 4_404),
            "louise-translate": (2_671, 8_005), "rerank-bge": (866, 1_027)}
    now = resident._wall()
    resident._write_memory(resident.Memory(
        sizes={(SERVER, m): big * MIB for m, (_r_, big) in real.items()},
        rest={(SERVER, m): rest * MIB for m, (rest, _b) in real.items()},
        total=32_656 * MIB, peaks={int(now // 600 * 600): 16_657 * MIB}))
    raw = json.loads(resident.memory_path().read_text())
    raw.pop("margin_basis")                                          # the file the node holds today
    resident.memory_path().write_text(json.dumps(raw))
    mem = resident.read_memory()
    assert mem.peaks == {}, "a margin measured against partial readings is that error, not growth"
    want = [_r("louise-chat", "chat"), _r("omnivoice", "text to speech"), _r("rerank-bge", "reranker"),
            _r("vega-nemotron", "query encoder", "encoder"), _r("louise-translate", "translation")]
    p = resident.plan(want, mem, threshold=0.95, used={}, now=now)
    counted = {x.resident.model: x.counted // MIB for x in p.placed}
    assert counted == {"louise-chat": 5_790, "omnivoice": 2_676, "rerank-bge": 866, "vega-nemotron": 4_404,
                       "louise-translate": 8_005}, "a whole reading as at rest, a partial one at the largest"
    # the beat drops the file's partial rests and keeps the whole ones
    node.held |= {"louise-chat"}
    _system(monkeypatch, node, {"louise-chat": 7_000})
    _card(monkeypatch, 32_656, 7_400)
    _beat([])
    rest = resident.read_memory().rest
    assert rest[(SERVER, "louise-chat")] == 5_790 * MIB and rest[(SERVER, "rerank-bge")] == 866 * MIB
    assert not {(SERVER, m) for m in ("omnivoice", "vega-nemotron", "louise-translate")} & set(rest)
    assert json.loads(resident.memory_path().read_text())["margin_basis"] == resident.MARGIN_BASIS


def test_a_partial_reading_never_becomes_the_processes_at_rest_size(monkeypatch, node):
    _system(monkeypatch, node, {})
    with model_load._lock:
        model_load._sizes[(SERVER, "m")] = 4_404 * MIB
        model_load._rest[(SERVER, "m")] = 31 * MIB                   # recorded before the floor
    node.held.add("m")
    _system(monkeypatch, node, {"m": 1_000})
    model_load.loaded_models(SERVER, max_age_s=0.0)
    assert model_load.rest_vram(SERVER, "m") is None, "partial, and the old partial one dropped"
    _system(monkeypatch, node, {"m": 4_000})
    model_load.loaded_models(SERVER, max_age_s=0.0)
    assert model_load.rest_vram(SERVER, "m") == 4_000 * MIB


def test_the_beat_releases_orphan_pins_of_the_set_every_ten_minutes(tmp_path, node, monkeypatch):
    from app.engines import model_pins
    asked = []
    monkeypatch.setattr(model_pins, "release_orphans", lambda keys, **kw: asked.append(sorted(keys)) or [])
    clock = {"mono": 1_000.0}
    monkeypatch.setattr(resident, "_now", lambda: clock["mono"])
    _beat([])
    _beat([])
    clock["mono"] += model_pins.ORPHAN_CHECK_S
    _beat([])
    assert len(asked) == 2 and asked[0] and all(k[0] == SERVER for k in asked[0])


# ---- a model on another card: speech to text on the integrated Radeon -------------

def _two_cards(monkeypatch, *, b70_used_mib: int, b70_pids: dict[int, int], igpu_pids: dict[int, int],
               ns: bool = True):
    """The probe's answer with the B70 and the processor's iGPU: {namespace
    pid: MiB} on each card (host pids differ, as the probe sees them)."""
    monkeypatch.setattr(config, "GPU_PROBE_URL", "http://gpu-probe:8080")

    def procs(pids):
        return [{"pid": 900_000 + p, "label": "?", "command": "backend", "container": "localai",
                 "vram": mib * MIB, "host": 0, **({"ns_pid": p} if ns else {})} for p, mib in pids.items()]

    def answer(url):
        return {"devices": [
            {"card": "card1", "pdev": "0000:03:00.0", "driver": "xe", "vendor_id": "0x8086",
             "device_id": "0xe223", "vendor": "Intel", "name": "Arc Pro B70", "vram_total": 32_656 * MIB,
             "vram_used": b70_used_mib * MIB, "processes": procs(b70_pids)},
            {"card": "card0", "pdev": "0000:13:00.0", "driver": "amdgpu", "vendor_id": "0x1002",
             "device_id": "0x164e", "vendor": "AMD", "name": "Raphael", "vram_total": 2_048 * MIB,
             "vram_used": sum(igpu_pids.values()) * MIB, "processes": procs(igpu_pids)}]}
    monkeypatch.setattr(gpu, "_get_json", answer)


def test_a_model_on_the_igpu_costs_the_b70_nothing(tmp_path, node, monkeypatch):
    """docs/notes/stt-on-igpu.md §4 step 3.5: the STT model moved to the
    processor's Radeon, in the same LocalAI. LocalAI's `size_vram` counts its
    bytes on that card; the B70's budget must not, nor the margin's sample
    subtract them from the B70's count. Seen on the B70 again, it counts."""
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(resident, "_wall", lambda: clock["t"])
    node.platform.write_text('[speech]\nstt_model = "parakeet-igpu"\n')
    node.held |= {"louise-chat", "parakeet-igpu"}
    _system(monkeypatch, node, {"louise-chat": 5_791, "parakeet-igpu": 1_400})
    model_load.loaded_models(SERVER)                       # the pids, as the runner numbers them
    pids = dict(model_load._pids[SERVER])
    _two_cards(monkeypatch, b70_used_mib=5_791 + 300, b70_pids={pids["louise-chat"]: 5_791},
               igpu_pids={pids["parakeet-igpu"]: 1_400})
    stt = _r("parakeet-igpu", "speech to text")
    _beat([])
    mem = resident.read_memory()
    assert mem.elsewhere == {(SERVER, "parakeet-igpu")}
    assert mem.margin(clock["t"]) == (300 * MIB, True), "the iGPU's 1,400 MiB are not the B70's"
    assert (SERVER, "parakeet-igpu") not in mem.sizes and (SERVER, "parakeet-igpu") not in mem.rest
    assert mem.sizes[(SERVER, "louise-chat")] == 5_791 * MIB, "the set's sizes are kept: the beat saw it"
    assert mem.total == 32_656 * MIB, "the card is the B70: its processes hold the most"
    resident.reset()                                       # a restart: the file keeps it
    p = resident._plan_now([_r("louise-chat", "chat"), stt])
    placed = {pl.resident.model: pl for pl in p.placed}
    assert placed["parakeet-igpu"].counted == 0 and placed["parakeet-igpu"].fits
    assert "on another card" in placed["parakeet-igpu"].why
    assert resident.room(stt) is None, "nothing of the B70 to check"
    # the same model loaded on the B70 (the YAML back to a card backend): it counts again
    _two_cards(monkeypatch, b70_used_mib=5_791 + 1_400 + 300,
               b70_pids={pids["louise-chat"]: 5_791, pids["parakeet-igpu"]: 1_400}, igpu_pids={})
    with model_load._lock:
        model_load._systems.clear()
    _beat([])
    mem = resident.read_memory()
    assert mem.elsewhere == set()
    assert resident._plan_now([stt]).placed[0].counted == 1_400 * MIB


def test_a_probe_that_gives_no_namespace_pid_tells_nothing_apart(tmp_path, node, monkeypatch):
    """A probe one deploy behind: every model counts as before."""
    node.platform.write_text('[speech]\nstt_model = "parakeet-igpu"\n')
    node.held |= {"louise-chat", "parakeet-igpu"}
    _system(monkeypatch, node, {"louise-chat": 5_791, "parakeet-igpu": 1_400})
    model_load.loaded_models(SERVER)
    pids = dict(model_load._pids[SERVER])
    _two_cards(monkeypatch, b70_used_mib=5_791 + 1_400 + 300, b70_pids={pids["louise-chat"]: 5_791},
               igpu_pids={pids["parakeet-igpu"]: 1_400}, ns=False)
    _beat([])
    mem = resident.read_memory()
    assert mem.elsewhere == set()
    assert mem.sizes[(SERVER, "parakeet-igpu")] == 1_400 * MIB


def test_the_shared_context_budget_is_kept_beside_the_weights_whatever_the_growth(tmp_path, node, monkeypatch):
    """Operator, 2026-11-23 (B) and 2026-11-24: "I meant separate 'models and
    weights' from the context, because we use a 'shared' context and it has
    to be considered in a separated budget". The weights budget is the line
    less the growth measured AND the shared context budget: a quiet window
    (growth 0) keeps it, and a busy one (growth 4,000 MiB, held by models
    that keep their buffers) does not eat it."""
    now = 1_800_000_000.0
    want = [_r("louise-chat", "chat")]
    mem = resident.Memory(sizes={(SERVER, "louise-chat"): 6_000 * MIB}, rest={(SERVER, "louise-chat"): 6_000 * MIB},
                          total=32_656 * MIB)
    bucket = int(now // resident.MARGIN_BUCKET_S * resident.MARGIN_BUCKET_S)
    mem.peaks[bucket] = 0
    quiet = resident.plan(want, mem, threshold=0.95, used={}, now=now)
    assert quiet.measured and quiet.margin == 0
    assert quiet.budget == int(0.95 * 32_656 * MIB) - resident.CONTEXT_RESERVE
    assert quiet.says() == ("the budget is 27,761 MiB for weights (the 0.95 line 31,023 MiB − growth 0 MiB, "
                            "measured over 6 h − the shared context budget 3,262 MiB, its floor: no on-demand "
                            "context is known)")
    mem.peaks[bucket] = 4_000 * MIB
    busy = resident.plan(want, mem, threshold=0.95, used={}, now=now)
    assert busy.budget == int(0.95 * 32_656 * MIB) - 4_000 * MIB - resident.CONTEXT_RESERVE, \
        "the growth and the context budget are two things: both kept"
    # the reclaimer's line moved to 0.98 in LocalAI's settings: the keeper reads it
    assert resident.plan(want, mem, threshold=0.98, used={}, now=now).budget == \
        int(0.98 * 32_656 * MIB) - 4_000 * MIB - resident.CONTEXT_RESERVE


def test_an_on_demand_encoder_counts_at_its_weights_and_its_context_in_the_shared_budget(tmp_path, node,
                                                                                         monkeypatch):
    """Operator, 2026-11-24: the weights and the shared context are two
    budgets. The node's figures: qwen3-embedding-4b holds 2,737 MiB of
    weights and was seen at 5,685 MiB with its context, before the option;
    LocalAI now reads it at its weights, working or not. So it counts 2,737
    for weights, its 2,948 MiB context is the shared budget's, a context live
    on the card is not growth, and what goes past it is."""
    monkeypatch.setattr(model_load, "context_on_demand", lambda url, model: model == "vega-4b")
    _a_minute_a_reading(monkeypatch)                # at rest from its second reading on
    resident._write_memory(resident.Memory(sizes={(SERVER, "vega-4b"): 5_685 * MIB}, total=32_656 * MIB))
    resident.reset()
    sizes = {"louise-chat": 6_000, "louise-translate": 7_900, "vega-4b": 2_737}
    node.held |= set(sizes)
    _system(monkeypatch, node, sizes)
    card = _card(monkeypatch, 32_656, sum(sizes.values()))
    g = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    _beat([g])
    mem = resident.read_memory()
    assert mem.rest[(SERVER, "vega-4b")] == 2_737 * MIB, "its weights, kept in the file for a restart"
    assert mem.margin(resident._wall()) == (0, True)
    card["used"] = sum(sizes.values()) + 2_948                        # its context live at the sample
    _beat([g])
    assert resident.read_memory().margin(resident._wall()) == (0, True), "a live context is not growth"
    card["used"] = sum(sizes.values()) + 2_948 + 1_500                # and 1,500 MiB of something else
    _beat([g])
    assert resident.read_memory().margin(resident._wall()) == (1_500 * MIB, True), "what goes past it is"
    p = resident._plan_now(resident.wanted([g], embed_mode=_mode, sw=resident.switches()))
    four_b = next(x for x in p.placed if x.resident.model == "vega-4b")
    assert four_b.counted == 2_737 * MIB and four_b.largest == 5_685 * MIB
    assert p.contexts == (("vega-4b", 2_948 * MIB),) and p.reserve == resident.CONTEXT_RESERVE, \
        "one context known, under the floor: the floor is the budget"
    assert p.budget == int(0.95 * 32_656 * MIB) - 1_500 * MIB - resident.CONTEXT_RESERVE


def test_a_wrong_weights_figure_is_replaced_the_next_time_the_model_rests(tmp_path, node, monkeypatch):
    """The node, 2026-11-24, an hour after the two budgets went live:
    nemotron-3-embed-1b counted 2,229 MiB of weights and 2,175 of context. At
    rest, alone on the card, it holds 2,513 (as on 11-23): 2,229 was a reading
    taken on its way there, and the fewest reading of all was kept for ever.
    Its weights are what its process holds AT REST, and that replaces the
    file's figure, upward too; one reading under them changes nothing."""
    key = (SERVER, "vega-nemo")
    monkeypatch.setattr(model_load, "context_on_demand", lambda url, model: model == "vega-nemo")
    _a_minute_a_reading(monkeypatch)
    resident._write_memory(resident.Memory(sizes={key: 4_404 * MIB}, rest={key: 2_229 * MIB},
                                           total=32_656 * MIB))
    resident.reset()
    sizes = {"louise-chat": 6_000, "vega-nemo": 2_513}
    node.held |= set(sizes)
    _system(monkeypatch, node, sizes)
    _card(monkeypatch, 32_656, sum(sizes.values()))
    g = _with(_collection(tmp_path, "gutenberg"), "vega-nemo", "lazy")
    nemo = _r("vega-nemo", "document", collections=("gutenberg",))
    assert resident._rest_size(nemo, resident.read_memory()) == 2_229 * MIB, "not seen at rest yet: the file's"
    _beat([g])
    mem = resident.read_memory()
    assert mem.rest[key] == 2_513 * MIB, "what it holds at rest, in the file for a restart"
    assert resident._rest_size(nemo, mem) == 2_513 * MIB
    assert resident._context_size(nemo, mem) == (4_404 - 2_513) * MIB, "and its context is the rest of its largest"
    assert mem.margin(resident._wall()) == (0, True), "nothing of it reads as growth"
    sizes["vega-nemo"] = 2_229                                         # a reading on its way, seen once
    model_load.loaded_models(SERVER, max_age_s=0.0)
    sizes["vega-nemo"] = 2_513
    _beat([g])
    assert resident.read_memory().rest[key] == 2_513 * MIB, \
        "bytes that have just moved are not a rest: its weights stand"
    assert resident._rest_size(nemo, resident.read_memory()) == 2_513 * MIB


def test_a_model_that_was_asked_a_moment_ago_is_not_at_rest_whatever_it_holds(tmp_path, node, monkeypatch):
    """A stream that works without pause keeps its context from one request
    to the next (app/rage/keep.py): the model holds its weights AND its
    context, the same bytes reading after reading. That is not a rest, and
    the bytes alone cannot say so — nor can `/system`'s cpu, which behind
    VeGa is the wrapper's (scheduling.md, Perugia). The node's record of its
    last request does: asked less than AT_REST_S ago, nothing is noted."""
    key = (SERVER, "vega-nemo")
    monkeypatch.setattr(model_load, "context_on_demand", lambda url, model: model == "vega-nemo")
    _a_minute_a_reading(monkeypatch)
    resident._write_memory(resident.Memory(sizes={key: 4_404 * MIB}, rest={key: 2_513 * MIB},
                                           total=32_656 * MIB))
    resident.reset()
    sizes = {"louise-chat": 6_000, "vega-nemo": 4_404}                 # working: its context held
    node.held |= set(sizes)
    _system(monkeypatch, node, sizes)
    _card(monkeypatch, 32_656, sum(sizes.values()))
    g = _with(_collection(tmp_path, "gutenberg"), "vega-nemo", "lazy")
    nemo = _r("vega-nemo", "document", collections=("gutenberg",))
    monkeypatch.setattr(resident, "_last_used", lambda: {key: resident._wall() - 3.0})
    _beat([g])
    _beat([g])
    assert resident.read_memory().rest[key] == 2_513 * MIB, "serving: what it holds is not its weights"
    assert resident._rest_size(nemo, resident.read_memory()) == 2_513 * MIB
    # the same bytes with nobody asking: a context a request without a keep left held.
    # Counted whole until it next rests at its weights: the cautious side, and not for ever
    monkeypatch.setattr(resident, "_last_used", lambda: {key: resident._wall() - 600.0})
    _beat([g])
    assert resident.read_memory().rest[key] == 4_404 * MIB
    sizes["vega-nemo"] = 2_513
    _beat([g])
    assert resident.read_memory().rest[key] == 2_513 * MIB, "replaced the next time it rests"


def test_the_shared_budget_is_the_two_largest_contexts_never_under_its_floor(monkeypatch):
    """Two on-demand encoders work in the same second 21.7 % of the day,
    three or more 0.16 % (shared-context.md §2): the budget holds the two
    largest contexts of the set. The node's three: 2,948 + 1,892 = 4,840 MiB,
    and 5,554 MiB more of weights fit than when each was counted whole."""
    figures = {"vega-qwen3-embedding-4b": (2_737, 5_685), "vega-nemotron-3-embed-1b": (2_512, 4_404),
               "vega-bge-m3": (621, 1_335)}
    monkeypatch.setattr(model_load, "context_on_demand", lambda url, model: model in figures)
    want = [_r(m, "query encoder", "encoder") for m in figures] + [_r("louise-chat", "chat")]
    mem = resident.Memory(sizes={(SERVER, m): big * MIB for m, (_w, big) in figures.items()},
                          rest={(SERVER, m): w * MIB for m, (w, _big) in figures.items()}, total=32_656 * MIB)
    mem.sizes[(SERVER, "louise-chat")] = mem.rest[(SERVER, "louise-chat")] = 4_894 * MIB
    budget, contexts = resident.shared_context(want, mem)
    assert budget == 4_840 * MIB
    assert contexts == (("vega-qwen3-embedding-4b", 2_948 * MIB), ("vega-nemotron-3-embed-1b", 1_892 * MIB))
    p = resident.plan(want, mem, threshold=0.98, used={}, now=1_800_000_000.0)
    counted = {x.resident.model: x.counted // MIB for x in p.placed}
    assert counted == {"louise-chat": 4_894, "vega-qwen3-embedding-4b": 2_737,
                       "vega-nemotron-3-embed-1b": 2_512, "vega-bge-m3": 621}
    assert sum(big - w for w, big in figures.values()) == 5_554
    assert "the shared context budget 4,840 MiB, vega-qwen3-embedding-4b 2,948 + vega-nemotron-3-embed-1b 1,892" \
        in p.says()
    # one alone, under the floor: the floor
    assert resident.shared_context(want[2:], mem) == (resident.CONTEXT_RESERVE, (("vega-bge-m3", 714 * MIB),))


# ---- AS ITS LOAD LEFT IT (2026-11-25) ---------------------------------------
#
# The node in query mode, München's readings: 45 GiB of models on a 32 GiB
# card, 13.3 GiB of them in host memory (gtt), six models at under 2 MiB on
# the card — and the 35B, 21,449 MiB loaded, counted by the keeper at 13,275:
# a reading taken while a slice of it was out, 0.62 of its largest, over
# REST_FLOOR and so "at rest", the fewest ever seen and so kept for ever. The
# budget held 8 GiB the card did not have and the keeper preloaded into them.

def _rows(monkeypatch, held: dict[str, tuple[int, int]]) -> None:
    """LocalAI's `/system` from a table a test edits: {model: (pid, MiB)}."""
    from app.engines import httpc
    inner = httpc.get
    monkeypatch.setattr(model_load, "_fetch_system", REAL_FETCH)

    def get(url, **kw):
        if url.endswith("/system"):
            rows = [{"id": m, "size_vram": mib * MIB, "process": {"pid": pid}}
                    for m, (pid, mib) in sorted(held.items())]
            return SimpleNamespace(status_code=200, json=lambda: {"loaded_models": rows})
        return inner(url, **kw)
    monkeypatch.setattr(httpc, "get", get)


def _read() -> None:
    with model_load._lock:
        model_load._systems.clear()
    assert model_load.held_sizes(SERVER, max_age_s=0.0) is not None


def test_what_a_load_left_is_its_first_steady_reading_and_a_smaller_one_never_lowers_it(node, monkeypatch):
    _a_minute_a_reading(monkeypatch)
    held = {"louise-chat": (7, 6_000)}
    _rows(monkeypatch, held)
    _read()
    _read()
    assert model_load.rest_of_load(SERVER, "louise-chat") is None, \
        "this process started with it loaded: it did not see what the load left"
    held["big"] = (41, 9_000)                       # a load begins under this process's eyes
    _read()
    held["big"] = (41, 17_000)
    _read()
    held["big"] = (41, 21_449)
    _read()
    assert model_load.rest_of_load(SERVER, "big") is None, "its bytes moved at every reading: still loading"
    _read()
    assert model_load.rest_of_load(SERVER, "big") == 21_449 * MIB, "the same bytes a minute later"
    held["big"] = (41, 13_275)                      # the driver put a slice of it in host memory
    _read()
    _read()
    assert model_load.rest_of_load(SERVER, "big") == 21_449 * MIB, "the same process, fewer bytes: not at rest"
    assert model_load.rest_vram(SERVER, "big") == 13_275 * MIB, \
        "the fewest reading over half the largest: what the keeper counted until 2026-11-25"
    held["big"] = (55, 20_000)                      # loaded again: another process
    _read()
    assert model_load.rest_of_load(SERVER, "big") is None
    _read()
    assert model_load.rest_of_load(SERVER, "big") == 20_000 * MIB
    del held["big"]
    _read()
    assert model_load.rest_of_load(SERVER, "big") is None, "gone: nothing is said of a load that is over"


def test_a_reading_taken_with_a_slice_in_host_memory_never_lowers_what_a_model_rests_at(tmp_path, node, monkeypatch):
    said: list[tuple[str, str]] = []
    resident.set_log(lambda level, text: said.append((level, text)))
    _a_minute_a_reading(monkeypatch)
    held = {"louise-chat": (7, 21_449), "louise-translate": (8, 7_900)}
    node.held |= set(held)
    _rows(monkeypatch, held)
    card = _card(monkeypatch, 32_656, 29_349)
    _beat([])
    chat = (SERVER, "louise-chat")
    assert resident.read_memory().rest[chat] == 21_449 * MIB, \
        "never learnt, the card holding everything whole: what its process holds, read twice the same"
    peaks = dict(resident.read_memory().peaks)
    # three more models and the card is over its total: the driver pages, and the idle 35B is read short
    held |= {"vega-a": (9, 5_000), "vega-b": (10, 4_000), "vega-c": (11, 3_000)}
    _beat([])                                         # each seen whole once
    held["louise-chat"] = (7, 13_275)
    held["vega-c"] = (11, 1)
    card["used"] = 32_417
    _beat([])
    mem = resident.read_memory()
    assert mem.rest[chat] == 21_449 * MIB, "0.62 of its largest, over the floor — and still not at rest"
    assert (SERVER, "vega-c") not in mem.rest or mem.rest[(SERVER, "vega-c")] > 1 * MIB
    p = resident._plan_now([_r("louise-chat", "chat")])
    assert p.placed[0].counted == 21_449 * MIB, "the budget counts the card's bytes, not the ones in host memory"
    over = [t for level, t in said if level == "warn" and "OVER-COMMITTED" in t]
    assert len(over) == 1, "said when the three loads made it so — the beat before a model read short"
    assert "take 41,349 MiB at rest against the card's 32,656 MiB" in over[0], said
    got = resident._overcommitted([SERVER], resident.read_memory(), (32_656 * MIB, 32_417 * MIB))
    assert got == (41_349 * MIB, 32_656 * MIB, ("vega-c",)), "both signs: the sum, and the model read short"
    assert resident.read_memory().peaks == peaks or max(resident.read_memory().peaks.values()) == max(peaks.values()), \
        "no margin is sampled from a card that holds part of its models elsewhere"
    _beat([])
    assert len([t for _l, t in said if "OVER-COMMITTED" in t]) == 1, "said once, not every beat"
    for m in ("vega-a", "vega-b", "vega-c"):
        del held[m]
    held["louise-chat"] = (7, 21_449)
    card["used"] = 29_349
    _beat([])
    assert any("holds its models whole again" in t for _l, t in said), said
    resident.set_log(lambda level, text: None)


def test_nothing_is_learnt_of_a_model_first_met_on_an_over_committed_card(tmp_path, node, monkeypatch):
    _a_minute_a_reading(monkeypatch)
    resident._write_memory(resident.Memory(
        sizes={(SERVER, "louise-chat"): 21_449 * MIB, (SERVER, "louise-translate"): 8_005 * MIB,
               (SERVER, "vega-a"): 5_000 * MIB}, total=32_656 * MIB))
    resident.reset()
    held = {"louise-chat": (7, 13_275), "louise-translate": (8, 5_635), "vega-a": (9, 5_000)}
    node.held |= set(held)
    _rows(monkeypatch, held)
    _card(monkeypatch, 32_656, 32_417)
    _beat([])
    mem = resident.read_memory()
    assert (SERVER, "louise-chat") not in mem.rest and (SERVER, "louise-translate") not in mem.rest, \
        "the card at 99 % and no model reading short: a slice of one may be out, so nothing is learnt now"
    p = resident._plan_now([_r("louise-chat", "chat"), _r("louise-translate", "translation")])
    assert [x.counted // MIB for x in p.placed] == [21_449, 8_005], "each at its largest until it is known"


def test_a_load_the_keeper_saw_replaces_what_the_file_remembered(tmp_path, node, monkeypatch):
    _a_minute_a_reading(monkeypatch)
    chat = (SERVER, "louise-chat")
    resident._write_memory(resident.Memory(sizes={chat: 21_449 * MIB}, rest={chat: 13_275 * MIB},
                                           total=32_656 * MIB))
    resident.reset()
    held = {"louise-translate": (8, 7_900)}
    _rows(monkeypatch, held)
    card = _card(monkeypatch, 32_656, 7_900)
    want = [_r("louise-chat", "chat")]
    resident._remember(want)                          # the model is not loaded
    assert resident.read_memory().rest[chat] == 13_275 * MIB
    held["louise-chat"] = (9, 21_449)                 # the mode's switch loads it
    card["used"] = 29_349
    resident._remember(want)
    assert resident.read_memory().rest[chat] == 21_449 * MIB, "as its load left it, replacing the file's"


def test_at_rest_sizes_kept_under_the_fewest_reading_rule_are_not_read(tmp_path, node):
    now = 1_800_000_000.0
    chat = (SERVER, "louise-chat")
    resident._write_memory(resident.Memory(sizes={chat: 21_449 * MIB}, rest={chat: 13_275 * MIB},
                                           total=32_656 * MIB, peaks={int(now // 600 * 600): 6_480 * MIB}))
    raw = json.loads(resident.memory_path().read_text())
    assert raw["rest_basis"] == resident.REST_BASIS
    raw.pop("rest_basis")                                             # the file the node holds today
    raw["margin_basis"] = 2
    resident.memory_path().write_text(json.dumps(raw))
    mem = resident.read_memory()
    assert mem.rest == {} and mem.peaks == {} and mem.sizes[chat] == 21_449 * MIB, \
        "the largest sizes are kept; a rest that may be a paged reading, and the margin measured against it, are not"
    p = resident.plan([_r("louise-chat", "chat")], mem, threshold=0.98, used={}, now=now)
    assert p.placed[0].counted == 21_449 * MIB


def test_a_chat_model_over_the_budget_is_not_preloaded_and_its_room_is_handed_to_nobody(tmp_path, node):
    # the node in query mode, 15:58:24Z: "louise-chat-qwen3.6-35b-a3b — chat — rank 1 of 13 … the models placed
    # above it take 0 MiB and it needs 21,416 MiB" of a budget of 19,545 — "not preloaded", and the budget
    # then filled with the models below it, on the card beside the 35B the mode had loaded
    now = 1_800_000_000.0
    chat, madlad, tts = (SERVER, "louise-chat"), (SERVER, "louise-translate"), (SERVER, "omnivoice")
    mem = resident.Memory(sizes={chat: 21_449 * MIB, madlad: 8_005 * MIB, tts: 2_867 * MIB},
                          total=32_656 * MIB, peaks={int(now // 600 * 600): 6_480 * MIB},
                          penalty=919 * MIB, penalty_at=now)
    p = resident.plan([_r("louise-chat", "chat"), _r("louise-translate", "translation"),
                       _r("omnivoice", "text to speech")], mem, threshold=0.98, used={}, now=now)
    first = p.placed[0]
    assert first.resident.model == "louise-chat" and first.counted == 21_449 * MIB
    assert max(0, 32_002 - 6_480 - resident.CONTEXT_RESERVE // MIB - 919) < 21_449, "it does not fit the budget"
    assert not first.fits and "it needs 21,449 MiB" in first.detail, "still not preloaded: the budget's word"
    assert "its room is kept for it" in first.detail
    assert [x.fits for x in p.placed[1:]] == [False, False], "nothing is preloaded into room the chat model holds"
    assert all("the models placed above it take 21,449 MiB" in x.detail for x in p.placed[1:])


def test_a_chat_model_that_fits_is_placed_as_any_other(tmp_path, node):
    now = 1_800_000_000.0
    chat, madlad = (SERVER, "louise-chat"), (SERVER, "louise-translate")
    mem = resident.Memory(sizes={chat: 5_790 * MIB, madlad: 8_005 * MIB}, total=32_656 * MIB)
    p = resident.plan([_r("louise-chat", "chat"), _r("louise-translate", "translation")], mem,
                      threshold=0.98, used={}, now=now)
    assert [x.fits for x in p.placed] == [True, True]
    assert all(x.why.startswith("in the budget") for x in p.placed)


def test_no_document_encoder_is_in_the_set_where_the_node_embeds_nothing(tmp_path, node):
    # the node in query mode, 16:30Z: "cold start: vega-medcpt-article-ov … (for resident encoder (pubmed))"
    pubmed = _with(_collection(tmp_path, "pubmed"), "vega-medcpt-article-ov", "all", query_model="vega-medcpt-query")
    books = _with(_collection(tmp_path, "gutenberg"), "vega-qwen3-embedding-4b", "all")
    both = resident.wanted([pubmed, books], embed_mode=_mode)
    roles = {r.model: r.roles for r in both}
    assert "encoder" in roles["vega-medcpt-article-ov"] and "encoder" in roles["vega-qwen3-embedding-4b"]
    none = {r.model: r.roles for r in resident.wanted([pubmed, books], embed_mode=_mode, embeds=False)}
    assert "vega-medcpt-article-ov" not in none, "a document-only encoder: no question uses it"
    assert none["vega-medcpt-query"] == ("query encoder",)
    assert none["vega-qwen3-embedding-4b"] == ("query encoder",), "the same model answers the questions: it stays"
    node_state.set_worker_state("acquire-only", by="query mode")
    assert resident.node_embeds() is False and resident.node_embeds("running") is True


def test_thirteen_models_at_rest_on_a_card_that_holds_them_are_not_over_committed(tmp_path, node, monkeypatch):
    """The sum of their LARGEST sizes is over the card — each includes its
    working context — and that is not over-commitment: at rest they fit
    (the node in embed mode, 28.4 of 32.7 GiB). The margin is sampled."""
    said: list[tuple[str, str]] = []
    resident.set_log(lambda level, text: said.append((level, text)))
    _a_minute_a_reading(monkeypatch)
    rest = {"louise-chat": 5_790, "louise-translate": 7_900} | {f"vega-{i}": 1_400 for i in range(11)}
    largest = {m: int(v * 1.6) for m, v in rest.items()}
    resident._write_memory(resident.Memory(
        sizes={(SERVER, m): v * MIB for m, v in largest.items()},
        rest={(SERVER, m): v * MIB for m, v in rest.items()}, total=32_656 * MIB))
    resident.reset()
    assert sum(largest.values()) > 32_656 > sum(rest.values())
    held = {m: (100 + i, v) for i, (m, v) in enumerate(sorted(rest.items()))}
    node.held |= set(held)
    _rows(monkeypatch, held)
    _card(monkeypatch, 32_656, sum(rest.values()) + 700)
    _beat([])
    assert not [t for _l, t in said if "OVER-COMMITTED" in t], said
    assert resident.read_memory().margin(resident._wall()) == (700 * MIB, True), "the growth is sampled as before"
    resident.set_log(lambda level, text: None)


def test_an_over_committed_card_is_said_not_warned_of_where_the_rule_in_force_pages(tmp_path, node, monkeypatch):
    # the operator, 2026-11-25: "A for paging" — in query mode the card holding more than its size is the
    # card as it is meant to be; München's first line after 881caff was at "warn"
    from app.store import node_mode
    # embed mode pages too since 2026-12-02 (the models used in the last 30 min); custom: the file's unload
    for mode, level in (("query", "info"), ("embed", "info"), ("custom", "warn")):
        resident.reset()
        said: list[tuple[str, str]] = []
        resident.set_log(lambda lv, text: said.append((lv, text)))
        node_mode.switch(mode, by="test")
        resident._say_overcommitted((48_090 * MIB, 32_656 * MIB, ("vega-bge-m3",)))
        (lv, text), = [x for x in said if "OVER-COMMITTED" in x[1]]
        assert lv == level, mode
        assert ("the rule in force here" in text) == (mode != "custom")
    resident.set_log(lambda level, text: None)


# ---- query mode: the translation model preloaded over the card, to be paged -----
# operator, 2026-12-08: "pre load MADLAD in query mode and page it eventually". In
# query mode the 35B takes the card's budget and MADLAD was "not preloaded": a
# question after a quiet spell paid its cold load on the language step.

def _query_budget_mem(now):
    chat, madlad, tts = (SERVER, "louise-chat"), (SERVER, "louise-translate"), (SERVER, "omnivoice")
    total, margin = 32_656, 4_000
    budget = int(0.98 * total * MIB) - margin * MIB - resident.CONTEXT_RESERVE
    mem = resident.Memory(sizes={chat: budget - 2_000 * MIB, madlad: 4_850 * MIB, tts: 1_672 * MIB},
                          total=total * MIB, peaks={int(now // 600 * 600): margin * MIB})
    return mem, budget


def test_in_query_mode_the_translation_model_is_preloaded_over_the_card_and_takes_room_from_nobody(tmp_path, node):
    now = 1_800_000_000.0
    mem, budget = _query_budget_mem(now)
    want = [_r("louise-chat", "chat"), _r("louise-translate", "translation"), _r("omnivoice", "text to speech")]
    before = resident.plan(want, mem, threshold=0.98, used={}, now=now)
    after = resident.plan(want, mem, threshold=0.98, used={}, now=now, over=resident.OVER_THE_CARD_IN_QUERY_MODE)
    assert [(x.resident.model, x.fits, x.over) for x in before.placed] == [
        ("louise-chat", True, False), ("louise-translate", False, False), ("omnivoice", True, False)], \
        "the budget's word: 2,000 MiB left after the chat model, MADLAD needs 4,850, speech 1,672"
    assert [(x.resident.model, x.fits, x.over) for x in after.placed] == [
        ("louise-chat", True, False), ("louise-translate", True, True), ("omnivoice", True, False)]
    madlad = after.placed[1]
    assert madlad.why.startswith("preloaded over the card, to be paged — the budget is ")
    assert "it needs 4,850 MiB" in madlad.why and "operator, 2026-12-08" in madlad.why
    assert (SERVER, "louise-translate") in after.fitting
    # its bytes are taken from nobody: what is placed below it is placed as without it
    assert [x.why for x in after.placed[2:]] == [x.why for x in before.placed[2:]]


def test_the_chat_model_is_never_preloaded_over_the_card(tmp_path, node):
    now = 1_800_000_000.0
    mem = resident.Memory(sizes={(SERVER, "louise-chat"): 40_000 * MIB}, total=32_656 * MIB)
    p = resident.plan([_r("louise-chat", "chat", "translation")], mem, threshold=0.98, used={}, now=now,
                      over=frozenset({"chat", "translation"}))
    assert not p.placed[0].fits and not p.placed[0].over and "its room is kept for it" in p.placed[0].detail


def test_only_query_mode_preloads_over_the_card(tmp_path, node, monkeypatch):
    from app.engines import model_evict
    now = resident._wall()
    mem, _budget = _query_budget_mem(now)
    want = [_r("louise-chat", "chat"), _r("louise-translate", "translation")]
    for query, over in ((False, False), (True, True)):
        monkeypatch.setattr(model_evict, "query_mode", lambda q=query: q)
        assert resident._plan_now(want, mem).placed[1].over is over, query
    monkeypatch.setattr(model_evict, "query_mode", lambda: 1 / 0)
    assert resident._plan_now(want, mem).placed[1].over is False, "an unread mode: the budget's word"


def _query_card(monkeypatch, node):
    """The node in query mode: the 35B loaded, the card 4,000 MiB fuller than its models, MADLAD out."""
    from app.store import node_mode
    node_mode.switch("query", by="test")
    node.held |= {"louise-chat"}
    _system(monkeypatch, node, {"louise-chat": 21_449})
    _known(louise_chat=21_449, louise_translate=8_005)
    _card(monkeypatch, 32_656, 21_449 + 4_000)


def test_the_keepers_preload_over_the_card_is_made_only_by_paging(tmp_path, node, monkeypatch):
    from app.engines import model_evict
    _query_card(monkeypatch, node)
    asked = []

    def make_room(server, **kw):
        asked.append((kw["for_what"], kw.get("page_only")))
        with model_evict._paging_lock:                 # what `_page` promises the host
            model_evict._paging[(model_load.server_of(server), "louise-translate")] = (kw["need"], time.time())
        return model_evict.Outcome(True, kw["need"], 0, why="paged", paged=kw["need"])
    monkeypatch.setattr(model_evict, "make_room", make_room)
    out = _beat([])
    assert "louise-translate" in node.warmed and (SERVER, "louise-translate") not in out["out_of_budget"]
    assert asked == [("the preload of louise-translate", True)], "its room by paging only"
    assert model_evict._paging == {}, "a warm that ended no load of ours ends its promise (München, dc32926a, B)"
    said = [t for _, t in node.said if "preloaded over the card, to be paged" in t]
    assert len(said) == 1 and said[0].startswith("resident: louise-translate — translation — ")
    node.held.discard("louise-translate")
    node.warmed.clear()
    _beat([])
    assert len([t for _, t in node.said if "preloaded over the card, to be paged" in t]) == 1, "said once"


def test_a_preload_over_the_card_that_cannot_page_stays_unloaded_and_unloads_nothing(tmp_path, node, monkeypatch):
    from app.engines import model_evict
    _query_card(monkeypatch, node)
    monkeypatch.setattr(model_evict, "make_room", lambda server, **kw: model_evict.Outcome(
        False, kw["need"], 0, host="the host is short",
        why="the preload of louise-translate is made only by paging, and it cannot page now"))
    _beat([])
    assert "louise-translate" not in node.warmed and node.unloads == []
    assert any("louise-translate" in t and "stays unloaded" in t and "made only by paging" in t
               for _, t in node.said)


# ---- embed mode: the set is the embedders (operator, 2026-12-17) ---------------------

def test_in_embed_mode_the_set_is_the_document_encoders_of_the_collections_embedding_all(tmp_path, node):
    """The operator, 2026-12-17, verbatim: "In embed mode chat related models
    shall not even be preloaded; only embedders belonging to collections
    with an "all" embedding profile enabled shall be preloaded"."""
    node.platform.write_text('[speech]\nstt_model = "whisper"\ntts_model = "omnivoice"\n')
    lazy = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy", reranker="rerank-bge")
    full = _with(_collection(tmp_path, "wikidata"), "vega-nemotron", "all", query_model="vega-nemotron-q",
                 reranker="rerank-bge")
    p2p = _with(_collection(tmp_path, "pubmed"), "vega-medcpt-article", "p2p", query_model="vega-medcpt-query")
    off = _with(_collection(tmp_path, "wikipedia"), "vega-bge-m3", "off")
    got = resident.wanted([lazy, full, p2p, off], embed_mode=_mode, embedders_only=True)
    assert [(r.server, r.model, r.roles, r.collections) for r in got] == \
        [(SERVER, "vega-nemotron", ("encoder",), ("wikidata",))], \
        "no chat, translation, reranker, query encoder, speech; no lazy/p2p/off encoder"
    assert resident.wanted([lazy, full], embed_mode=_mode, embeds=False, embedders_only=True) == [], \
        "a run mode that embeds nothing preloads nothing"
    assert resident.wanted([full], embed_mode=lambda c: "lazy", embedders_only=True) == [], \
        "the mode the worker applies decides, not the file's default"
    node.platform.write_text('[models]\nkeep_ask_resident = false\n')
    assert resident.wanted([full], embed_mode=_mode, embedders_only=True) == [], "the Ask switch still rules"


def test_in_embed_mode_a_beat_preloads_the_all_encoder_and_never_the_chat(tmp_path, node, monkeypatch):
    from app.engines import model_evict
    monkeypatch.setattr(model_evict, "embed_mode", lambda: True)
    lazy = _with(_collection(tmp_path, "gutenberg"), "vega-4b", "lazy")
    full = _with(_collection(tmp_path, "wikidata"), "vega-nemotron", "all")
    out = _beat([lazy, full])
    assert node.warmed == ["vega-nemotron"], "never used, preloaded all the same: it embeds"
    assert out["set"] == [(SERVER, "vega-nemotron")]
    node.warmed.clear()
    monkeypatch.setattr(model_evict, "embed_mode", lambda: False)
    _beat([lazy, full])
    assert {"louise-chat", "louise-translate", "vega-4b"} <= set(node.warmed), "query/custom: as before"


def test_one_tier_table_for_the_keeper_the_card_and_the_room():
    """B2 (voice-first §4; docs/notes/room-order.md §4.2): 1 chat, translation and
    speech; 2 query encoders and rerankers; 3 the rest. The question card's
    roles are tiers 1 and 2 of the same table, never a list of their own."""
    from app.ask import question_card
    tier = {role: t for role, (t, _place) in resident.TIER_OF.items()}
    assert {r for r, t in tier.items() if t == 1} == {"chat", "translation", "text to speech", "speech to text",
                                                        "voice activity"}
    assert {r for r, t in tier.items() if t == 2} == {"query encoder", "reranker"}
    assert question_card.QUESTION_ROLES is resident.QUESTION_ROLES
    assert resident.QUESTION_ROLES == {r for r, t in tier.items() if t <= 2}
