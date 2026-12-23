"""The card's eviction: the oldest REAL use goes first, and Louise chooses it
before LocalAI's reclaimer has to (operator, 2026-11-16: "some embedders have
not been used in a long time; those ones shall always be evincted instead of
the ones that are actively used, either for embedding of for querying";
app/engines/model_evict.py, app/engines/model_use.py).

Measured before (München, 12 h of LocalAI's log, 2026-11-16): the reclaimer
evicted louise-translate-madlad 9 times out of 10, minutes after its use,
while omnivoice, the rerankers, medcpt, qwen3-4b and dar-legal-it, unused for
hours, stayed — because the keeper's warms and the run check's texts count
as use in LocalAI's own LRU."""
from __future__ import annotations

import time
from collections import Counter
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from app.store import config, node_state
from app.engines import embeddings, gpu, model_evict, model_load, model_pins, model_use, resident
from app.hold import runs as runs_mod
from tests.test_resident import _card, _system, node  # noqa: F401 — `node` is a fixture

#: the runner's `/system` reader as shipped (conftest replaces it)
REAL_FETCH = model_load._fetch_system
S = "http://localai:8080"
MIB = 1 << 20
NOW = time.time()          # the use rows are real epoch seconds
H = 3600.0


@pytest.fixture(autouse=True)
def _now_is_taken_when_the_test_starts():
    """NOW is the TEST's moment, not the module's collection: in the full
    ordered suite a test runs ~30 min after its module is imported, and the
    eviction's "last used 9.0 h ago", read against the real clock, said 9.4 h
    (München's node run, 2026-11-18)."""
    global NOW
    NOW = time.time()


class Runner:
    """LocalAI as the eviction sees it: `/system` with sizes and CPU, the
    reclaimer's setting, each model's pin, the backend shutdown — every
    request counted; and the GPU probe, whose count follows what is loaded."""

    def __init__(self, models_mib: dict[str, int], *, extra_mib: int = 0, cpu=None, pinned=()):
        self.models = dict(models_mib)
        self.extra = extra_mib
        self.cpu = dict(cpu or {})
        self.pinned = set(pinned)
        self.calls: Counter = Counter()
        self.unloaded: list[str] = []

    def get(self, url, **kw):
        if url.endswith("/system"):
            self.calls["system"] += 1
            rows = [{"id": m, "size_vram": v * MIB, "process": {"pid": 10 + i, "cpu_percent": self.cpu.get(m, 0.0)}}
                    for i, (m, v) in enumerate(sorted(self.models.items()))]
            return SimpleNamespace(status_code=200, json=lambda: {"loaded_models": rows})
        if url.endswith("/api/settings"):
            self.calls["settings"] += 1
            return SimpleNamespace(status_code=200, json=lambda: {"memory_reclaimer_threshold": 0.95})
        if "/api/models/config-json/" in url:
            self.calls["pin"] += 1
            m = url.rsplit("/", 1)[1]
            return SimpleNamespace(status_code=200, json=lambda: {"name": m, "pinned": m in self.pinned})
        raise AssertionError(f"unexpected GET {url}")

    def put(self, url, **kw):
        *_, m, action = url.split("/")
        (self.pinned.add if action == "pin" else self.pinned.discard)(m)
        return SimpleNamespace(status_code=200)

    def post(self, url, json=None, **kw):
        if url.endswith("/backend/shutdown"):
            self.calls["shutdown"] += 1
            self.unloaded.append(json["model"])
            self.models.pop(json["model"], None)
            return SimpleNamespace(status_code=200)
        raise AssertionError(f"unexpected POST {url}")

    def gpu(self, url):
        self.calls["gpu"] += 1
        used = (sum(self.models.values()) + self.extra) * MIB
        return {"devices": [{"card": "card1", "pdev": "0000:03:00.0", "driver": "xe", "vendor_id": "0x8086",
                             "device_id": "0xe223", "vendor": "Intel", "name": "Arc Pro B70",
                             "vram_total": 32_656 * MIB, "vram_used": used,
                             "processes": [{"pid": 7, "label": "x", "command": "llama-server",
                                            "container": "localai", "vram": used, "host": 0}]}]}


@pytest.fixture
def card(monkeypatch, tmp_path, isolated_config):
    from app.engines import httpc

    def make(models_mib, **kw) -> Runner:
        r = Runner(models_mib, **kw)
        monkeypatch.setattr(model_load, "_fetch_system", REAL_FETCH)
        monkeypatch.setattr(httpc, "get", r.get)
        monkeypatch.setattr(httpc, "post", r.post)
        monkeypatch.setattr(httpc, "put", r.put)
        monkeypatch.setattr(config, "GPU_PROBE_URL", "http://gpu-probe:8080")
        monkeypatch.setattr(gpu, "_get_json", r.gpu)
        return r
    monkeypatch.setattr(model_pins, "_path", lambda: tmp_path / "state" / "model-pins.json")
    monkeypatch.setattr(model_evict, "ROOM_WAIT_S", 0.0)
    # the host has room unless a test says otherwise: never this machine's MemAvailable
    monkeypatch.setattr(model_evict, "host_available", lambda: 256 << 30)
    monkeypatch.setattr(model_load, "_record", lambda c: None)     # no cold-start line from a thread
    said: list[str] = []
    resident.reset()
    resident.set_log(lambda level, text: said.append(text))
    model_load.reset()
    model_use.reset()
    node_state.set_worker_state("running")
    make.said = said
    yield make
    resident.reset()
    resident.set_log(model_pins.node_event)
    model_load.reset()


def _used(**ago_h: float) -> None:
    """Real use rows: each model last used `ago_h` hours before NOW."""
    for m, h in ago_h.items():
        node_state.touch_encoder(S, m.replace("_", "-"), now=NOW - h * H)


def _in_set(*models: str) -> None:
    """Models of the resident set (known to Louise, used or not)."""
    with resident._lock:
        resident._last = {(S, m): resident.Resident(S, m, ("query encoder",)) for m in models}


def _known(**mib: int) -> None:
    with model_load._lock:
        for m, v in mib.items():
            model_load._sizes[(S, m.replace("_", "-"))] = v * MIB


# ---- the order -------------------------------------------------------------------

def test_eligible_says_which_may_go_and_victims_take_the_fewest_in_the_room_s_order():
    """`eligible` filters by the constraints and orders nothing (docs/notes/room-order.md §4.1: the
    order is room_order's alone); `victims` takes the fewest, in that order."""
    from app.engines import room_order
    loaded = [model_evict.Loaded("chat", 7_000, NOW - 60), model_evict.Loaded("omnivoice", 1_700, NOW - 9 * H),
              model_evict.Loaded("medcpt", 400, None), model_evict.Loaded("qwen3-4b", 2_900, NOW - 5 * H),
              model_evict.Loaded("busy", 4_000, None, busy=True)]
    assert [v.model for v in model_evict.eligible(loaded, NOW)] == ["chat", "omnivoice", "medcpt", "qwen3-4b"]
    assert [v.model for v in model_evict.eligible(loaded, NOW - 6 * H)] == ["omnivoice", "medcpt"], \
        "only what was used before the horizon"
    assert model_evict.eligible(loaded, None) == [], "a never-used model makes no one give way"
    order = [v for v in room_order.plan("", model_evict.eligible(loaded, NOW), question=True).order]
    first, freed = [], 0
    for v in order:
        first.append(v.model)
        freed += v.size
        if freed >= 2_000:
            break
    assert [v.model for v in model_evict.victims(loaded, need=2_000, free=0, horizon=NOW)] == first, \
        "the fewest, in the room's order"
    assert model_evict.victims(loaded, need=1_000, free=1_000, horizon=NOW) == []
    assert model_evict.victims(loaded, need=99_000, free=0, horizon=NOW) is None


# ---- (a) the room's order (app/engines/room_order.py) ------------------------------

def _roles(**roles: str) -> None:
    """Models of the resident set with their roles (`model=role`)."""
    with resident._lock:
        resident._last = {(S, m.replace("_", "-")): resident.Resident(S, m.replace("_", "-"), (role,))
                          for m, role in roles.items()}


def _costs(monkeypatch, **cold_s: float) -> None:
    """Measured cold costs, seconds (app/model_costs.json)."""
    from app.engines import room_order
    monkeypatch.setattr(room_order, "_table", lambda: {m.replace("_", "-"): {"cold": v} for m, v in cold_s.items()})


def test_what_is_needed_soon_stays_and_the_rest_goes_by_its_cost_per_gib(card, monkeypatch):
    """The night of 2026-11-16, in small, under the room's order (docs/notes/room-order.md
    §4.3): MADLAD, used 5 min ago, and the chat model are needed soon (custom mode: the
    question's path) and stay; of the others, the lowest GreedyDual-Size H goes first —
    with no rise of L yet, the cheapest to bring back per GiB: qwen3-4b (16.0 s / 2.8 GiB)
    before omnivoice (10.9 s / 1.7 GiB), and alone it makes the room."""
    r = card({"louise-translate-madlad": 8_000, "omnivoice-cpp": 1_700, "vega-qwen3-embedding-4b": 2_900,
              "louise-chat": 7_300}, extra_mib=11_000)              # 30,900 used: 123 MiB under the line
    _used(louise_translate_madlad=5 / 60, omnivoice_cpp=9, vega_qwen3_embedding_4b=5, louise_chat=0.1)
    _roles(louise_translate_madlad="translation", louise_chat="chat", vega_qwen3_embedding_4b="encoder")
    _costs(monkeypatch, omnivoice_cpp=10.87, vega_qwen3_embedding_4b=16.0, louise_translate_madlad=8.0,
           louise_chat=39.7)
    _known(vega_dar_legal_it=2_300)
    out = model_evict.make_room_for(S, "vega-dar-legal-it", horizon=NOW)
    assert out.fits is True and r.unloaded == ["vega-qwen3-embedding-4b"]
    assert "louise-translate-madlad" in r.models and "louise-chat" in r.models
    line = [t for t in card.said if t.startswith("card: unloaded")]
    assert len(line) == 1 and "vega-qwen3-embedding-4b (last used 5.0 h ago, 2,900 MiB, ~16.0 s back cold)" \
        in line[0]


def test_the_needed_soon_go_last_the_cheapest_first_and_the_biggest_last(card, monkeypatch):
    """§16: "lo scarico per ultimo il più grosso". Only needed-soon models are left: the
    cheapest to bring back goes first, the 35B last by its own cost, not its name."""
    r = card({"louise-translate-madlad": 8_000, "louise-chat": 20_000}, extra_mib=2_000)
    _used(louise_translate_madlad=1, louise_chat=1)
    _roles(louise_translate_madlad="translation", louise_chat="chat")
    _costs(monkeypatch, louise_translate_madlad=8.0, louise_chat=39.7)
    _known(big=8_000)
    assert model_evict.make_room_for(S, "big", horizon=NOW).fits is True
    assert r.unloaded == ["louise-translate-madlad"], "MADLAD (8.0 s) before the chat model (39.7 s)"


def test_a_model_never_used_goes_before_one_used(card, monkeypatch):
    r = card({"vega-medcpt-query": 2_000, "omnivoice-cpp": 1_700}, extra_mib=27_000)
    _in_set("vega-medcpt-query")
    _used(omnivoice_cpp=20)
    _known(louise_chat=1_500)
    assert model_evict.make_room_for(S, "louise-chat", horizon=NOW).fits is True
    assert r.unloaded == ["vega-medcpt-query"]


def test_nothing_is_unloaded_when_even_all_would_not_make_the_room(card, monkeypatch):
    r = card({"omnivoice-cpp": 1_700}, extra_mib=29_000)
    _used(omnivoice_cpp=20)
    _known(big=8_000)
    out = model_evict.make_room_for(S, "big", horizon=NOW)
    assert out.fits is False and r.unloaded == [], "their reloads would be paid for nothing"


def test_a_hand_load_is_not_unloaded_at_first_sight(card, monkeypatch):
    """The operator's 35B, loaded by hand: no use row, not in the set. Since
    2026-11-29 ("B") it is adopted (tests/test_keeper_adopts_hand_loads.py),
    its last use being when Louise first saw it: now, so not at once."""
    r = card({"qwen3.6-35b": 20_000}, extra_mib=10_000)
    _known(louise_chat=7_300)
    assert model_evict.make_room_for(S, "louise-chat", horizon=NOW).fits is False and r.unloaded == []


def test_a_busy_backend_is_left_alone(card, monkeypatch):
    r = card({"vega-bge-m3": 2_000, "omnivoice-cpp": 1_700}, extra_mib=26_500, cpu={"vega-bge-m3": 90.0})
    _used(vega_bge_m3=30, omnivoice_cpp=2)
    _known(louise_chat=2_500)
    assert model_evict.make_room_for(S, "louise-chat", horizon=NOW).fits is True
    assert r.unloaded == ["omnivoice-cpp"]


def test_a_persons_question_preempts_a_busy_model_it_does_not_use_after_the_idle_ones(card, monkeypatch):
    """Operator, 2026-12-07: "the query should have the highest priority".
    München's describe run held the 35B describer busy; the question's query
    encoder found no room, its cold start ran out its bound and the search
    took 162.5 s. A question's room (`preempt`) takes a busy model it does not
    use too — after every idle one; pinned and protected models still stay."""
    r = card({"louise-describe-35b": 20_000, "omnivoice-cpp": 1_700}, extra_mib=8_500,
             cpu={"louise-describe-35b": 95.0})
    _used(louise_describe_35b=0.01, omnivoice_cpp=2)
    _known(vega_qwen3_embedding_4b=3_900)
    out = model_evict.make_room_for(S, "vega-qwen3-embedding-4b", horizon=NOW)
    assert out.fits is False and r.unloaded == [], "work's load: the busy describer is left alone"
    out = model_evict.make_room_for(S, "vega-qwen3-embedding-4b", horizon=NOW, preempt=True)
    assert out.fits is True and r.unloaded == ["omnivoice-cpp", "louise-describe-35b"], \
        "the idle one first, then the busy one the question does not use"


def test_only_this_process_s_question_preempts_and_every_model_it_asked_for_stays(card, monkeypatch):
    """Review of 08c05bc2: keyed on the node's claim, ANY load made while a
    person asked — the describe pass's own reload, a gate, the worker — took
    the question's priority, and could unload the question's busy reranker
    (only chat and the translator were kept). A load pre-empts only where
    THIS process asks, and every model its questions asked for stays."""
    from app.rage import dispatch
    got: list[dict] = []
    monkeypatch.setattr(model_evict, "need_of", lambda server, model: 6_000 * MIB)
    monkeypatch.setattr(model_evict, "make_room",
                        lambda server, **kw: got.append(kw) or model_evict.Outcome(True))
    monkeypatch.setattr(dispatch, "interactive_active", lambda: True)     # a person asks, elsewhere
    card({})
    model_evict.before_load(S, "louise-describe-35b")
    assert got[-1]["preempt"] is False and not got[-1]["protect"], "another process's load: its own rule"
    with dispatch.searching():
        model_evict.question_asked(S, "louise-rerank-nemotron-1b")       # the question's reranker
        model_evict.before_load(S, "vega-qwen3-embedding-4b")
        assert got[-1]["preempt"] is True
        assert (S, "louise-rerank-nemotron-1b") in set(got[-1]["protect"]), "its own busy reranker stays"
        with model_use.not_work():
            model_evict.before_load(S, "vega-qwen3-embedding-4b")
        assert got[-1]["preempt"] is False, "Louise's own load (a warm, a check) keeps its rule"
    model_evict.before_load(S, "louise-describe-35b")
    assert got[-1]["preempt"] is False, "the question over: nothing pre-empts"
    assert model_evict.question_asked(S, "x") is None


def test_a_question_s_model_is_noted_by_its_load_loaded_or_not(card):
    from app.rage import dispatch
    card({"louise-rerank-nemotron-1b": 1_200})
    model_load.ensure_loaded(S, "louise-rerank-nemotron-1b", lambda b: None, caller="rerank", max_age_s=0.0)
    assert model_evict.question_asked(S, None) is None, "no question here: nothing noted"
    with dispatch.searching():
        model_load.ensure_loaded(S, "louise-rerank-nemotron-1b", lambda b: None, caller="rerank", max_age_s=0.0)
        assert (S, "louise-rerank-nemotron-1b") in model_evict.question_asked(S, None)


# ---- (b) a warm or a check is no use ----------------------------------------------

def test_warm_and_check_traffic_writes_no_use(card, monkeypatch):
    """The run check's sixteen texts at every start, a gate, a calibration
    — `embed_calibration` and `Answers` — and a block marked `not_work`
    write no row; a document embed and a query do."""
    recipe = SimpleNamespace(url=S, model="vega-qwen3-embedding-4b", query_url=None, query_model=None,
                             api="vega")

    def fake_embed(texts, *a, recipe=None, **kw):
        embeddings._touch(recipe)                       # as `_post` does on every answer
        return [[1.0] for _ in texts]
    monkeypatch.setattr(embeddings, "_embed_texts", fake_embed)
    monkeypatch.setattr(embeddings, "_embed_one_at_a_time", lambda texts, recipe=None, **kw: fake_embed(texts, recipe=recipe))
    monkeypatch.setattr(embeddings, "_side", lambda r, q: r)
    monkeypatch.setattr(embeddings, "_pin", lambda r, **kw: nullcontext())
    embeddings._touched.clear()
    node_state.touch_encoder(S, "seed", now=NOW)        # the store exists, as on a node
    embeddings.embed_calibration(recipe, ["a", "b"])
    embeddings.embed_calibration(recipe, ["a"], one_at_a_time=True)
    runs_mod.Answers(lambda texts, seen: fake_embed(texts, recipe=recipe))(["a"])
    with model_use.not_work():
        model_use.touch(S, "louise-chat")
    assert set(node_state.encoder_last_used()) == {(S, "seed")}, "no warm, no check counts"
    embeddings.embed_query(SimpleNamespace(name="c"), "a question", recipe=recipe)
    model_use.touch(S, "louise-chat")
    assert {(S, "vega-qwen3-embedding-4b"), (S, "louise-chat")} <= set(node_state.encoder_last_used())


def test_the_keeper_s_warm_writes_no_use(node, monkeypatch):           # noqa: F811
    """A preload is no use: a warm that writes the row (as a real request's
    call site would) writes nothing inside the keeper's load."""
    from app.engines import translate
    node.held.add("louise-chat")
    node_state.touch_encoder(S, "seed", now=NOW)
    monkeypatch.setattr(translate, "warm", lambda: (model_use.touch(S, "louise-translate"),
                                                    node.held.add("louise-translate")))
    resident.beat([], embed_mode=lambda c: "off")
    resident.wait_warm(5)
    assert "louise-translate" in node.held
    assert (S, "louise-translate") not in node_state.encoder_last_used()



# ---- (c) a pinned model is never unloaded ----------------------------------------

def test_a_pinned_model_is_never_unloaded(card, monkeypatch):
    """Pinned for a holder in Louise's record (an embed batch, a gate), or
    pinned in LocalAI only (the operator's): both stay, however old."""
    r = card({"vega-nemotron": 4_400, "omnivoice-cpp": 3_500, "rerank-bge": 1_500},
             extra_mib=20_000, pinned={"rerank-bge"})
    _used(vega_nemotron=50, omnivoice_cpp=1, rerank_bge=40)
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, "vega-nemotron", "worker embed wikidata") is True
    r.calls.clear()
    _known(louise_chat=3_000)
    assert model_evict.make_room_for(S, "louise-chat", horizon=NOW).fits is True
    assert r.unloaded == ["omnivoice-cpp"], "nemotron (held) and rerank-bge (LocalAI's pin) stay"
    assert r.calls["pin"] <= 2, "one pin read per victim tried, in the order, never one per model loaded"
    _known(more=9_000)
    assert model_evict.make_room_for(S, "more", horizon=NOW).fits is False
    assert "vega-nemotron" in r.models and "rerank-bge" in r.models


# ---- (d) the keeper never evicts a more recent use for a preload -------------------

def _keeper_setup(monkeypatch, node, *, old_h: float):                 # noqa: F811
    monkeypatch.setattr(model_evict, "ROOM_WAIT_S", 0.0)
    sizes = {"louise-chat": 16_000, "vega-old": 6_000, "vega-recent": 2_000, "louise-translate": 7_900}
    node.held |= {"louise-chat", "vega-old", "vega-recent"}
    _system(monkeypatch, node, sizes)
    with model_load._lock:
        model_load._sizes[(S, "louise-translate")] = 7_900 * MIB
    _card(monkeypatch, 32_656, 24_000)                                 # 7,023 MiB under the line
    node_state.touch_encoder(S, "louise-translate", now=NOW - 1 * H)
    node_state.touch_encoder(S, "louise-chat", now=NOW - 120)
    node_state.touch_encoder(S, "vega-recent", now=NOW - 10)
    node_state.touch_encoder(S, "vega-old", now=NOW - old_h * H)


def test_the_keeper_preloads_by_unloading_a_model_used_longer_ago(node, monkeypatch):   # noqa: F811
    _keeper_setup(monkeypatch, node, old_h=5)
    resident.beat([], embed_mode=lambda c: "off")
    resident.wait_warm(5)
    assert node.unloads == ["vega-old"] and "louise-translate" in node.held
    assert {"louise-chat", "vega-recent"} <= node.held


def test_the_keeper_does_not_preload_what_would_evict_a_more_recent_use(node, monkeypatch):  # noqa: F811
    """MADLAD's thrash, ended: the preload waits rather than take the room of
    a model used since."""
    _keeper_setup(monkeypatch, node, old_h=0.5)                         # used after MADLAD
    resident.beat([], embed_mode=lambda c: "off")
    resident.wait_warm(5)
    assert node.unloads == [] and "louise-translate" not in node.held
    waits = [t for _, t in node.said if "stays unloaded" in t]
    assert len(waits) == 1 and "louise-translate" in waits[0] and "used more recently" in waits[0]


# ---- (e) the cost: one `/system` per load decision ---------------------------------

@pytest.mark.parametrize("n", [3, 30])
def test_a_decision_reads_system_once_whatever_the_number_of_models(card, monkeypatch, n):
    models = {f"vega-{i}": 100 for i in range(n)} | {"omnivoice-cpp": 1_700}
    r = card(models, extra_mib=31_000 - sum(models.values()))
    for i in range(n):
        node_state.touch_encoder(S, f"vega-{i}", now=NOW - 60)
    _used(omnivoice_cpp=9)
    _known(louise_chat=1_500)
    r.calls.clear()
    assert model_evict.make_room_for(S, "louise-chat", horizon=NOW).fits is True
    assert r.unloaded == ["omnivoice-cpp"]
    assert r.calls["system"] == 1, "one `/system`, never one per model"
    assert r.calls["pin"] == 1 and r.calls["shutdown"] == 1, "one pin read per model unloaded, not per model"
    assert r.calls["settings"] == 1 and r.calls["gpu"] <= 2


def test_a_cold_load_makes_its_room_with_its_own_system_read(card, monkeypatch):
    """`ensure_loaded`'s cold-load hook: the room made before the load, from
    the `/system` read that found the model cold — one read in all; a real
    request may take the room of any older use."""
    r = card({"omnivoice-cpp": 1_700, "louise-chat": 7_300}, extra_mib=22_000)
    _used(omnivoice_cpp=9, louise_chat=0.01)
    _roles(louise_chat="chat")                                       # needed soon: the room's last resort
    _known(vega_bge_m3=1_500)
    loads = []
    model_load.ensure_loaded(S, "vega-bge-m3", lambda bound: loads.append(1), caller="query embedding",
                             max_age_s=0.0)
    assert loads == [1] and r.unloaded == ["omnivoice-cpp"] and r.calls["system"] == 1


def test_a_check_s_cold_load_takes_no_room_from_a_more_recent_use(card, monkeypatch):
    """A run check loading its encoder is Louise's own load: its horizon is
    the model's own last real use, so it never evicts the chat model used
    since — the load goes as before, and the reclaimer decides."""
    r = card({"louise-chat": 7_300}, extra_mib=22_500)
    _used(louise_chat=0.01, vega_qwen3_embedding_4b=6)
    _known(vega_qwen3_embedding_4b=2_900)
    with model_use.not_work():
        model_load.ensure_loaded(S, "vega-qwen3-embedding-4b", lambda bound: None, caller="run check",
                                 max_age_s=0.0)
    assert r.unloaded == []


def test_with_the_node_paused_a_cold_load_unloads_nothing(card, monkeypatch):
    r = card({"omnivoice-cpp": 1_700}, extra_mib=29_000)
    _used(omnivoice_cpp=9)
    _known(vega_bge_m3=1_500)
    node_state.set_worker_state("paused")
    model_load.ensure_loaded(S, "vega-bge-m3", lambda bound: None, caller="query embedding", max_age_s=0.0)
    assert r.unloaded == []


def test_a_room_refused_names_the_models_pinned_by_work_and_the_load_hook_says_it(card, monkeypatch):
    """München, 2026-11-26, the switch to query mode: "louise-chat-qwen3.6-35b-a3b
    is 10,172 MiB over the 0.98 line … room is made by unloading" — and nothing
    was unloaded and no line said why: the embed mode's batches still pinned
    their encoders. The load went into the full card and died 75 s later.
    SINCE 2026-11-30 (operator, "D+A": nothing pages beside work) such a load
    WAITS for the work, bounded, and is then deferred: it is never sent into
    the full card beside running jobs."""
    card({"vega-nemotron": 4_400, "vega-bge-m3": 900}, extra_mib=26_000)
    _used(vega_nemotron=1, vega_bge_m3=2)
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, "vega-nemotron", "worker embed wikidata") is True
    assert model_pins.hold(S, "vega-bge-m3", "worker embed wikipedia") is True
    _known(chat_35b=21_715)
    got = model_evict.make_room_for(S, "chat-35b", horizon=NOW)
    assert got.fits is False and "vega-bge-m3, vega-nemotron pinned by work in flight" in got.why
    assert got.deferred and got.working == ("vega-bge-m3", "vega-nemotron")
    said = []
    monkeypatch.setattr(model_evict, "_say", lambda level, m: said.append(m))
    monkeypatch.setattr(model_evict, "room_before_load", lambda server, model: got)
    t = [0.0]
    out = model_evict.before_load(S, "chat-35b", sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
    assert out is got and t[0] >= model_evict.WORK_WAIT_S, "asked again until the bound, then deferred"
    assert said and said[0].startswith("card: the load of chat-35b is deferred — ") \
        and "pinned by work in flight" in said[0] and "nothing pages beside work" in said[0]


# ---- the card refused a request memory: asked once more (operator, 2026-11-29 "B", extended 2026-11-30) ----

def _no_room():
    return SimpleNamespace(status_code=503, headers={"Retry-After": "2"},
                           json=lambda: {"error": {"type": "no_room_on_device", "message": "x"}}, text="x")


def _ok():
    return SimpleNamespace(status_code=200, headers={}, json=lambda: {"ok": True}, text="ok")


@pytest.mark.parametrize("made, sent, last", [(True, 2, 200), (False, 1, 503)], ids=["room-made", "no-room"])
def test_a_refusal_for_room_makes_room_and_asks_once_more_never_twice(monkeypatch, made, sent, last):
    """The describer's vision encode at 11:54Z (2026-11-30): its pool's 52 MiB
    was refused on a full card (0041: the graph failed, the backend lived).
    Now the oldest idle model is unloaded, the question's own kept, and the
    request asked once more; where no room can be made the refusal stands, a
    deferral for the caller."""
    asked: list[dict] = []
    monkeypatch.setattr(model_evict, "room_for_refused",
                        lambda url, model, protect=(): asked.append({"model": model, "protect": list(protect)})
                        or model_evict.Outcome(made))
    monkeypatch.setattr(model_evict, "question_models", lambda: [(S, "louise-chat")])
    answers = iter([_no_room(), _no_room() if not made else _ok(), _no_room()])
    calls = []
    got = model_evict.ask_once_more(S, "louise-describe", lambda: calls.append(1) or next(answers))
    assert len(calls) == sent and got.status_code == last
    assert asked == [{"model": "louise-describe", "protect": [(S, "louise-chat")]}]


def test_any_other_answer_is_returned_as_it_came(monkeypatch):
    monkeypatch.setattr(model_evict, "room_for_refused", lambda *a, **k: pytest.fail("no room asked"))
    busy = SimpleNamespace(status_code=503, headers={}, json=lambda: {"error": {"type": "busy"}}, text="busy")
    for answer in (_ok(), busy, SimpleNamespace(status_code=500, headers={}, json=dict, text="")):
        assert model_evict.ask_once_more(S, "m", lambda a=answer: a) is answer


def test_every_model_a_question_or_a_pass_asks_goes_through_it():
    """The chat (and its tools), the reranker, the translator (warm and
    segment), the describer, a reader's spoken sentence: each request passes ask_once_more, as the query
    encoders' refusal does (app/engines/embeddings.py `_room_made_for`)."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "app"
    # the chat and chat_tools of engines/llm.py both pass it through `_post_with_room`
    for name, n in (("engines/llm.py", 1), ("ask/retrieval.py", 1), ("engines/translate.py", 2),
                    ("hold/describer.py", 1),
                    ("ask/speech.py", 1)):              # a reader's sentence (engine 0036, 2026-12-08)
        assert (root / name).read_text(encoding="utf-8").count("model_evict.ask_once_more(") == n, name


def test_a_refusal_never_unloads_an_encoder_a_gate_holds(card, monkeypatch):
    """The Image session's check (2026-11-30): the recovery's unload must never
    take an encoder in the middle of its gate — the gate's fresh loads would
    then measure another run. A gate and a re-check pin their encoder for their
    whole length (app/engines/run_check.py `_pinned`), and a pinned model is no victim,
    on the refusal's path too (`unload=True`)."""
    r = card({"vega-nemotron": 4_400, "louise-translate-madlad": 4_850}, extra_mib=23_000)
    _used(vega_nemotron=9, louise_translate_madlad=1)   # the gated encoder is the OLDEST use
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, "vega-nemotron", "gate wikidata query (pid 1)") is True
    out = model_evict.room_for_refused(S, "louise-describe")
    assert "vega-nemotron" not in r.unloaded and r.unloaded == ["louise-translate-madlad"]
    assert out.fits


# ---- #228: the line names why each model stayed (2026-12-15) ----------------------
# München's 11:40:10 line said "louise-describe-qwen3.6-35b-a3b were used more recently, are busy, or hold
# none": three reasons for one model, and a dump to tell which.

def _refused_beside_the_describer(card, *, cpu: float):
    r = card({"louise-describe": 22_700, "vega-medcpt-query": 482}, extra_mib=8_000,
             cpu={"louise-describe": cpu})
    _used(vega_medcpt_query=1)          # the describer has no use row: a hand load, as on the node
    return r


def test_a_busy_hand_load_is_named_busy_with_its_cpu(card):
    r = _refused_beside_the_describer(card, cpu=37.0)
    model_evict.hand_use(S, ["louise-describe"], now=NOW - 600)        # seen idle ten minutes ago
    out = model_evict.room_for_refused(S, "vega-qwen3", asked_by="a re-check")
    line = next(t for t in card.said if "refused vega-qwen3" in t)
    assert not out.fits and "louise-describe" not in r.unloaded
    assert "kept: louise-describe (busy, cpu 37 %)" in line and "hold none" not in line


def test_a_hand_load_first_seen_at_the_refusal_is_named_used_more_recently(card):
    r = _refused_beside_the_describer(card, cpu=0.0)                   # no hand record yet
    out = model_evict.room_for_refused(S, "vega-qwen3", asked_by="a re-check")
    line = next(t for t in card.said if "refused vega-qwen3" in t)
    assert not out.fits and "kept: louise-describe (used more recently, at " in line and not r.unloaded


def test_an_idle_hand_load_seen_before_gives_way_to_the_refused_model(card):
    """Rule B on the node's case: the 35B describer, idle and seen before the
    refusal, is unloaded for the re-check's context."""
    r = _refused_beside_the_describer(card, cpu=0.0)
    model_evict.hand_use(S, ["louise-describe"], now=NOW - 600)
    out = model_evict.room_for_refused(S, "vega-qwen3", asked_by="a re-check")
    assert out.fits and "louise-describe" in r.unloaded


def test_a_question_s_pre_emption_is_not_undone_by_a_use_stamped_after_its_call(card):
    """#228: a question's horizon is "now" when it was called, before the
    card's reads; a model work stamped in between read "used more recently,
    +1 s from the horizon" and kept what pre-emption gives way. A question
    decides as of its decision; work keeps its horizon as given."""
    r = card({"louise-describe": 22_700}, extra_mib=7_000)
    _used(louise_describe=0)                                     # stamped at NOW, after the call's horizon
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW - 5, for_what="m", exclude=("m",),
                                unload=True)
    assert not out.fits and r.unloaded == [] and "used more recently" in out.why, "work: as before"
    out = model_evict.make_room(S, need=6_000 * MIB, horizon=NOW - 5, for_what="m", exclude=("m",),
                                unload=True, preempt=True)
    assert out.fits and r.unloaded == ["louise-describe"], "a question: as of its decision"


def test_a_question_refused_its_memory_pre_empts_work_and_keeps_what_it_asked_for(card):
    """#228: refused memory for its query (503 `no_room_on_device`), a
    person's question made room from idle models only, and a describe pass's
    busy 35B kept the card. Where THIS process's question asks, the refusal
    pre-empts as its load does (operator, 2026-12-07: "the query should have
    the highest priority"); its own busy reranker stays. Not a question (the
    worker's re-check): the busy describer is left alone."""
    from app.rage import dispatch
    r = card({"louise-describe": 22_700, "louise-rerank": 3_300}, extra_mib=7_000,
             cpu={"louise-describe": 95.0, "louise-rerank": 90.0})
    _used(louise_rerank=0.01)
    out = model_evict.room_for_refused(S, "vega-qwen3", asked_by="a re-check")
    assert not out.fits and r.unloaded == [], "work: a busy model stays"
    with dispatch.searching():
        model_evict.question_asked(S, "louise-rerank")                  # the question's own reranker
        out = model_evict.room_for_refused(S, "vega-qwen3")
    assert out.fits and r.unloaded == ["louise-describe"], "the question pre-empts, its reranker stays"
    assert model_evict.question_asked(S, None) is None, "the question over: nothing noted"


def test_the_hand_record_forgets_a_model_only_once_it_is_unloaded(card):
    """#228: the worker knows a model the web does not (`resident.current()`
    is the worker's keeper's); the worker's reading dropped its hand entry, and
    the web's next found it "first seen now" — the one moment it may not give
    way. An entry is forgotten only once its model is no longer held."""
    card({"louise-describe": 22_700})
    model_evict.hand_use(S, ["louise-describe"], now=NOW - 600)         # the web: a hand load
    model_evict.hand_use(S, [], now=NOW, held=["louise-describe"])      # the worker, where it is known
    assert model_evict.hand_use(S, ["louise-describe"], now=NOW) == {(S, "louise-describe"): NOW - 600}
    model_evict.hand_use(S, [], now=NOW, held=[])                       # unloaded: forgotten
    assert model_evict.hand_use(S, ["louise-describe"], now=NOW + 5) == {(S, "louise-describe"): NOW + 5}


def test_the_hand_record_is_written_through_the_writer_s_own_temporary_file(card, monkeypatch):
    """A name shared by two processes' beats let one rename the other's
    half-written file into place; unreadable, every hand load reads "first
    seen now" — the moment it may not give way."""
    import os
    import threading
    from pathlib import Path
    card({"louise-describe": 22_700})
    moved: list[str] = []
    real = Path.replace
    monkeypatch.setattr(Path, "replace", lambda self, target: (moved.append(self.name), real(self, target))[1])
    model_evict.hand_use(S, ["louise-describe"], now=NOW)
    assert moved and all(f".{os.getpid()}.{threading.get_ident()}." in n for n in moved)
    assert model_evict.hand_use(S, ["louise-describe"], now=NOW + 5) == {(S, "louise-describe"): NOW}


def test_the_refused_response_is_closed_before_it_is_asked_once_more(monkeypatch):
    """A streamed answer holds its connection until it is closed
    (architecture's review of #1090)."""
    from types import SimpleNamespace
    said: list[str] = []
    refused = _no_room()
    refused.close = lambda: said.append("closed")
    monkeypatch.setattr(model_evict, "room_for_refused", lambda *a, **k: SimpleNamespace(fits=True))
    monkeypatch.setattr(model_evict, "question_models", list)
    answers = iter([refused, _ok()])

    def call():
        said.append("asked")
        return next(answers)
    model_evict.ask_once_more("http://x", "m", call)
    assert said == ["asked", "closed", "asked"]


# ---- a spoken question: the voice gives way (operator, 2026-12-10) ----------------

def test_a_spoken_question_on_a_full_card_loads_its_query_encoder_without_a_deferral(card, monkeypatch):
    """München's trace of "Parlami della Repubblica di Weimar." (2026-12-10,
    70.6 s): the microphone's VAD and STT, and the last answer's TTS, stayed
    pinned speech.IDLE_S (120 s) after their last call, through the whole
    search; the question's query encoder found "the models that may give way
    to it hold 1 MiB — silero-vad, louise-tts-omnivoice, parakeet…-b70 pinned
    by work in flight" and waited ~30 s, its reranker as long. Once the
    transcript is back the question takes those pins (speech.release_idle,
    at dispatch.question): its encoder's room is made of the idle voice."""
    from app.ask import speech
    from app.rage import dispatch
    voice = {"silero-vad": 60, "parakeet-b70": 2_600, "tts-omnivoice": 3_300}
    r = card(dict(voice), extra_mib=25_000)
    _used(silero_vad=0.001, parakeet_b70=0.001, tts_omnivoice=0.01)
    _known(vega_qwen3_embedding_4b=5_685)
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    monkeypatch.setattr(dispatch, "_harness", False)
    for h in list(speech._timers):
        speech._timers.pop(h).cancel()
    # the last answer read aloud, then the reader's clip: VAD and STT
    with speech.pinned(S, ["tts-omnivoice"]):
        pass
    with speech.pinned(S, ["silero-vad", "parakeet-b70"], "speech-input"):
        pass
    before = model_evict.make_room_for(S, "vega-qwen3-embedding-4b", horizon=time.time(), preempt=True)
    assert before.fits is False and "pinned by work in flight" in before.why, "the defect, as traced"
    # the question starts: the voice with nothing running gives way
    with dispatch.question(linger=0.0):
        assert model_pins.recorded() == set() or not any(m in voice for _s, m in model_pins.recorded())
        got = model_evict.make_room_for(S, "vega-qwen3-embedding-4b", horizon=time.time(), preempt=True)
    assert got.fits is True and not got.deferred, got.why
    assert set(r.unloaded) <= set(voice) and r.unloaded, r.unloaded
    assert speech._timers == {}, "no voice release left to come IDLE_S later"


def test_a_question_keeps_the_pin_of_a_voice_call_running_and_a_sentence_takes_none(card, monkeypatch):
    """A clip or a sentence RUNNING keeps its pin; a sentence read aloud is a
    step of the question (dispatch.question(voice=True)) and takes no pin."""
    from app.ask import speech
    from app.rage import dispatch
    card({"tts-omnivoice": 3_300, "parakeet-b70": 2_600}, extra_mib=1_000)
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    monkeypatch.setattr(dispatch, "_harness", False)
    released: list[str] = []
    real = model_pins.release
    monkeypatch.setattr(model_pins, "release", lambda h, *a, **k: (released.append(h), real(h, *a, **k)))
    for h in list(speech._timers):
        speech._timers.pop(h).cancel()
    with speech.pinned(S, ["parakeet-b70"], "speech-input"):          # the clip is being transcribed
        with dispatch.question(linger=0.0):
            assert "speech-input" not in released, "a call running keeps its pin"
    with speech.pinned(S, ["tts-omnivoice"]):
        pass
    with dispatch.question(linger=0.0, voice=True):
        assert "speech" not in released, "the next sentence's claim takes no voice pin"
    with dispatch.question(linger=0.0):
        assert {"speech", "speech-input"} <= set(released)


def test_with_a_question_s_chain_only_its_running_and_next_stages_stay(card, monkeypatch):
    """Item 3 (operator, 2026-12-10; app/ask/question_chain.py): a finished stage's model is no longer the
    question's — it gives way, parked where admitted, else paged, in Belady's order over the chain's
    next use. A model asked outside any chain stays as before."""
    from app.ask import question_chain
    from app.rage import dispatch
    got: list[dict] = []
    monkeypatch.setattr(model_evict, "need_of", lambda server, model: 6_000 * MIB)
    monkeypatch.setattr(model_evict, "make_room",
                        lambda server, **kw: got.append(kw) or model_evict.Outcome(True))
    card({})
    question_chain.reset()
    try:
        enc, rr, chat, tts = ((S, m) for m in ("vega-qwen3-embedding-4b", "louise-rerank-nemotron-1b",
                                               "louise-chat-35b", "tts-omnivoice"))
        question_chain.step("user:augusto", "search", [(chat, None), (enc, None), (rr, None)],
                            {"answer": [(chat, None)], "voice": [(tts, None)]})
        question_chain.step("user:augusto", "answer", [(chat, None)], {"voice": [(tts, None)]})
        with dispatch.searching():
            for m in (enc, rr, (S, "a-model-of-no-chain")):
                model_evict.question_asked(*m)
            model_evict.before_load(S, "tts-omnivoice")
        kw = got[-1]
        assert kw["question"] is True and kw["preempt"] is True
        assert set(kw["protect"]) == {chat, tts, (S, "a-model-of-no-chain")}, "the encoder and reranker are done"
        assert kw["next_use"](enc) is None and kw["next_use"](tts) == 1
    finally:
        question_chain.reset()


def test_the_chain_s_end_reload_keeps_the_voice_an_earlier_question_loaded(card, monkeypatch):
    """Architecture's review of 71e8478e: the end's reload is Louise's own load (protect=()), and could stop
    the text-to-speech model an earlier question loaded and this one meets next — a 13.6 s cold load for
    the voice (#60). While a chain is live, a load that is no question's keeps its running and next stages."""
    from app.ask import question_chain
    got: list[dict] = []
    monkeypatch.setattr(model_evict, "need_of", lambda server, model: 600 * MIB)
    monkeypatch.setattr(model_evict, "make_room",
                        lambda server, **kw: got.append(kw) or model_evict.Outcome(True))
    card({})
    question_chain.reset()
    try:
        chat, tts, stt = ((S, m) for m in ("louise-chat-35b", "tts-omnivoice", "stt-tdt"))
        question_chain.step("user:augusto", "heard", [(stt, None)])
        question_chain.step("user:augusto", "answer", [(chat, None)], {"voice": [(tts, None)]})
        with model_use.not_work():
            model_evict.before_load(S, "stt-tdt")
        assert got[-1]["question"] is False and got[-1]["preempt"] is False
        assert tts in set(got[-1]["protect"]) and chat in set(got[-1]["protect"]), "the voice stays"
    finally:
        question_chain.reset()
    with model_use.not_work():
        model_evict.before_load(S, "stt-tdt")
    assert not got[-1]["protect"], "no chain: Louise's own load keeps today's rule"


# ---- #240: a pass with the node stopped, no card to read (2026-12-17) ---------------
# The Louvre's night step: the pass container had no GPU probe to ask, its refusal said "no room
# made: the card cannot be read", and 12 idle models kept the card at 32.8 of 34.2 GB.

def test_a_refusal_makes_room_from_the_runners_sizes_when_the_card_cannot_be_read(card, monkeypatch):
    r = card({"vega-nemotron": 4_400, "louise-translate-madlad": 4_850}, extra_mib=23_000)
    _used(vega_nemotron=1, louise_translate_madlad=9)       # the translator is the oldest use
    monkeypatch.setattr(config, "GPU_PROBE_URL", "")        # no probe: the card unread
    out = model_evict.room_for_refused(S, "louise-describe")
    assert r.unloaded == ["louise-translate-madlad"] and out.fits
    assert not any("cannot be read" in t for t in card.said)


def test_a_refusal_with_the_card_unread_still_keeps_a_pin(card, monkeypatch):
    r = card({"vega-nemotron": 4_400}, extra_mib=23_000)
    _used(vega_nemotron=9)
    monkeypatch.setattr(config, "GPU_PROBE_URL", "")
    monkeypatch.setattr(model_pins, "_applies", lambda server, model: True)
    assert model_pins.hold(S, "vega-nemotron", "gate louvre.next figures (pid 1)") is True
    out = model_evict.room_for_refused(S, "louise-describe")
    assert not r.unloaded and not out.fits


def test_a_load_with_the_card_unread_decides_nothing(card, monkeypatch):
    """Before a refusal, nothing says the card is short: an unread card still unloads nothing."""
    r = card({"louise-translate-madlad": 4_850}, extra_mib=23_000)
    _used(louise_translate_madlad=9)
    monkeypatch.setattr(config, "GPU_PROBE_URL", "")
    out = model_evict.make_room(S, need=1 << 30, horizon=NOW, for_what="a load")
    assert out.fits is None and out.why == "the card cannot be read" and not r.unloaded
