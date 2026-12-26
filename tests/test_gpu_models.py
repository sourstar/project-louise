"""The System page's GPU panel by model (app/engines/gpu_models.py): every model
loaded in LocalAI with its VRAM, marked Louise's or the operator's, and what
the card holds outside them (operator, 2026-10-12: "either it can list all
the louise/others usage or it is pointless")."""
from types import SimpleNamespace as NS

from app.engines import gpu_models as gm

GIB = 1 << 30

COLLECTIONS = [
    NS(name="gutenberg", embed=NS(url="http://nas:30286", model="vega-qwen3", query_url=None, query_model="vega-qwen3"),
       reranker=NS(url="http://nas:30286/v1/rerank", model="louise-rerank-bge")),
    NS(name="pubmed", embed=NS(url="http://nas:30286", model="vega-article", query_url="http://nas:30286",
                               query_model="vega-query"),
       reranker=NS(url="http://nas:30286/v1/rerank", model="louise-rerank-medcpt")),
]

SYSTEM = {"loaded_models": [
    {"id": "vega-qwen3", "backend": "vega-louise-llama-cpp", "size_vram": 9 * GIB},
    {"id": "vega-article", "backend": "vega-louise-medcpt-article-ov", "size_vram": GIB // 2},
    {"id": "vega-query", "backend": "vega-louise-llama-cpp", "size_vram": GIB // 2},
    {"id": "louise-rerank-bge", "backend": "intel-sycl-f16-llama-cpp", "size_vram": GIB},
    {"id": "flux-dev", "backend": "stablediffusion-ggml", "size_vram": 6 * GIB},
]}


def test_louise_uses_name_the_collection_alone():
    """Operator, 2026-12-01: "The scope is redundant. A re-ranker will always
    be used as a re-ranker, an embedder as an embedder"."""
    uses = gm.louise_uses(COLLECTIONS, chat_model="louise-chat", translate_model="")
    assert uses["vega-qwen3"] == ["gutenberg"]
    assert uses["vega-article"] == ["pubmed"] and uses["vega-query"] == ["pubmed"]
    assert uses["louise-rerank-medcpt"] == ["pubmed"]
    assert uses["louise-chat"] == ["chat"] and "" not in uses


def test_a_space_with_figures_uses_its_figure_load():
    """2026-12-24: vega-nemotron-3-embed-1b-figures was listed as used by no
    collection while NeuRIS embedded its figures with it."""
    def col(name, figures, figures_model=None):
        return NS(name=name, reranker=None,
                  embed=NS(url="http://nas:30286", model="vega-nemotron-3-embed-1b", query_url=None,
                           query_model="vega-nemotron-3-embed-1b", figures_model=figures_model),
                  codex=NS(space=NS(figures=figures)))
    uses = gm.louise_uses([col("neuris", NS()), col("legi", None), NS(name="notes", embed=None, reranker=None)])
    assert uses["vega-nemotron-3-embed-1b-figures"] == ["neuris"], "the derived name, by the stage's resolution"
    assert uses["vega-nemotron-3-embed-1b"] == ["neuris", "legi"]
    named = gm.louise_uses([col("eurlex", NS(), figures_model="vega-own-figures")])
    assert named["vega-own-figures"] == ["eurlex"] and "vega-nemotron-3-embed-1b-figures" not in named


def test_one_origin_per_host_whatever_the_paths():
    assert gm.origins(COLLECTIONS, ("http://nas:30286/v1/chat", "", "http://other:8080/x")) == \
        ["http://nas:30286", "http://other:8080"]


def test_the_panel_marks_every_model_and_sums_the_two_sides():
    asked = []

    def get_json(url):
        asked.append(url)
        if url.startswith("http://other"):
            return {"detail": "not a LocalAI"}       # answers, but is no LocalAI: skipped
        return SYSTEM
    p = gm.panel(COLLECTIONS, extra_urls=("http://other:8080",), get_json=get_json)
    assert asked == ["http://nas:30286/system", "http://other:8080/system"]
    assert p["asked"] == ["http://nas:30286"] and p["failed"] == []
    assert [r.model for r in p["rows"]][:2] == ["vega-qwen3", "flux-dev"], "largest first"
    flux = next(r for r in p["rows"] if r.model == "flux-dev")
    assert not flux.louise and flux.uses == ()
    assert p["louise"] == 11 * GIB and p["other"] == 6 * GIB
    b = gm.bar(p, total=32 * GIB, used=18 * GIB)
    assert b["outside_bytes"] == GIB, "what the card counts and no model holds"
    assert round(b["louise"] + b["other"] + b["outside"] + b["free"], 6) == 100.0


def test_a_localai_that_does_not_answer_is_named_and_no_bar_is_drawn():
    def get_json(url):
        raise TimeoutError("down")
    p = gm.panel(COLLECTIONS, get_json=get_json)
    assert p["rows"] == [] and p["failed"] == ["http://nas:30286: TimeoutError"]
    assert gm.bar(p, total=32 * GIB, used=18 * GIB) is None


def test_two_addresses_of_one_localai_count_its_models_once():
    system = {"loaded_models": [{"id": "vega-qwen3", "backend": "b", "size_vram": GIB,
                                 "process": {"pid": 91, "started_at": "2026-10-11T09:25:28Z"}}]}
    p = gm.panel(COLLECTIONS, extra_urls=("http://192.168.178.10:30286",), get_json=lambda u: system)
    assert len(p["asked"]) == 2 and len(p["rows"]) == 1 and p["louise"] == GIB


def test_the_card_its_readings_and_the_governor_come_before_its_models():
    """The operator (2026-10-30): on the System tab the GPU's own figures
    come first, the list of the models it holds after them."""
    from dataclasses import replace

    from app.engines import gpu
    from app.surfaces import web
    p = gm.panel(COLLECTIONS, get_json=lambda url: SYSTEM)
    dev = gpu.GpuDevice(card="card0", pdev="0000:03:00.0", driver="xe", vendor_id="8086",
                        device_id="e223", vendor="Intel", name="Arc Pro B70",
                        vram_total=32 * GIB, vram_used=18 * GIB,
                        sensors=gpu.GpuSensors(fans=(1910,), temps=(("pkg", 73.0),), power_w=181.4))
    body = web.TEMPLATES.get_template("_fragments/gpu.html").render(
        state="ok", url="x", devices=(dev,), notes=(), models=p, model_bar=gm.bar,
        governor={"state": "running", "pinned": True, "rest_mhz": 400, "max_mhz": 2800})
    card, vram, fan = body.index("Arc Pro B70"), body.index("VRAM 18/32 GiB"), body.index("fan 1910 RPM")
    clock, models = body.index("clock held at 2800 MHz"), body.index("<th>model</th><th>used by</th>")
    assert card < fan < clock < vram < models, \
        "the card, its state (operator, 2026-12-03: before the VRAM bar), its memory, then its models"
    assert body.count("GPU governor") == 1, "the governor once, in the card"
    alone = web.TEMPLATES.get_template("_fragments/gpu.html").render(
        state="ok", url="x", devices=(replace(dev, vram_total=None, vram_used=None),), notes=(),
        governor={"state": "absent"})
    assert alone.count("GPU governor not running") == 1, "a card that reads no VRAM still shows it"


def _card(pdev, total, procs=()):
    from app.engines import gpu
    return gpu.GpuDevice(card="c", pdev=pdev, driver="xe", vendor_id="8086", device_id="0",
                         vendor=None, name=pdev, vram_total=total, vram_used=0, processes=procs)


def _proc(ns_pid):
    from app.engines import gpu
    return gpu.GpuProcess(9000 + ns_pid, "m", "llama-server", "c", GIB, 0, ns_pid=ns_pid)


def test_each_model_goes_to_the_card_its_backend_runs_on_and_the_rest_to_the_cpu():
    """Operator, 2026-11-11: "Add a CPU card with the models loaded". A model
    is the card's whose process list holds its backend's pid (`ns_pid`);
    unplaced with VRAM, the largest card's (a probe one deploy behind);
    unplaced with none, the CPU's (the live STT: a SYCL backend, size_vram 0,
    no /dev/dri fd — München, 2026-11-11)."""
    system = {"loaded_models": [
        {"id": "vega-qwen3", "backend": "vega-louise-llama-cpp", "size_vram": 9 * GIB,
         "process": {"pid": 41}},
        {"id": "stt-igpu", "backend": "vulkan-parakeet-cpp", "size_vram": 0, "process": {"pid": 77}},
        {"id": "louise-rerank-bge", "backend": "intel-sycl-f16-llama-cpp", "size_vram": GIB,
         "process": {"pid": 55}},
        {"id": "stt", "backend": "intel-sycl-f16-parakeet-cpp", "size_vram": 0, "process": {"pid": 66}},
    ]}
    models = gm.panel(COLLECTIONS, get_json=lambda url: system)
    b70, igpu = _card("0000:03:00.0", 32 * GIB, (_proc(41),)), _card("0000:c5:00.0", GIB // 2, (_proc(77),))
    cards = gm.by_card(models, (igpu, b70))
    assert [r.model for r in cards["0000:03:00.0"]["rows"]] == ["vega-qwen3"]
    assert [r.model for r in cards["0000:c5:00.0"]["rows"]] == ["stt-igpu"], "placed by its pid, VRAM 0 or not"
    assert [r.model for r in cards["cpu"]] == ["stt"]
    assert [r.model for r in cards["unplaced"]] == ["louise-rerank-bge"], \
        "holding VRAM, its pid on no card: two cards, so no guess"
    assert cards["0000:03:00.0"]["louise"] == 9 * GIB and cards["0000:03:00.0"]["asked"] == models["asked"]


def test_a_model_the_probe_cannot_place_is_never_put_on_a_card_by_guess():
    """The node, 2026-11-11: the probe could read no process (no
    CAP_SYS_PTRACE), and the iGPU's speech model was shown on the B70. With
    several cards an unplaced model is listed apart; with one, it is that
    card's."""
    models = gm.panel(COLLECTIONS, get_json=lambda url: SYSTEM)
    cards = gm.by_card(models, (_card("small", GIB), _card("big", 32 * GIB)))
    assert "big" not in cards and "small" not in cards
    assert len(cards["unplaced"]) == len(SYSTEM["loaded_models"]) and cards["cpu"] == []
    one = gm.by_card(models, (_card("big", 32 * GIB),))
    assert len(one["big"]["rows"]) == len(SYSTEM["loaded_models"]) and one["unplaced"] == []
    assert gm.by_card(models, ())["cpu"] == [], "no card at all: nothing invented"


def test_a_backend_on_two_cards_is_the_card_where_it_holds_the_most():
    from app.engines import gpu
    system = {"loaded_models": [{"id": "stt-igpu", "backend": "vulkan-parakeet-cpp", "size_vram": GIB,
                                 "process": {"pid": 77}}]}
    models = gm.panel(COLLECTIONS, get_json=lambda url: system)
    tiny = gpu.GpuProcess(1, "m", "x", "c", 4 << 20, 0, ns_pid=77)
    big = gpu.GpuProcess(1, "m", "x", "c", 500 << 20, 1300 << 20, ns_pid=77)
    cards = gm.by_card(models, (_card("b70", 32 * GIB, (tiny,)), _card("igpu", GIB // 2, (big,))))
    assert [r.model for r in cards["igpu"]["rows"]] == ["stt-igpu"] and "b70" not in cards


def test_a_model_whose_pid_is_its_wrappers_is_placed_by_its_child():
    """München, 2026-11-11: every vega- model under "card not known" — LocalAI's
    /system gives the wrapper's pid (run.sh, python vega_wrapper.py) and the
    card is held by its child, the backend (nemotron 4729 in /system, 4732 on
    the B70)."""
    from app.engines import gpu
    system = {"loaded_models": [{"id": "vega-nemotron-3-embed-1b", "backend": "vega-louise-llama-cpp",
                                 "size_vram": 2 * GIB, "process": {"pid": 4729}},
                                {"id": "stt-igpu", "backend": "vulkan-parakeet-cpp", "size_vram": GIB,
                                 "process": {"pid": 5509}}]}
    models = gm.panel(COLLECTIONS, get_json=lambda url: system)
    backend = gpu.GpuProcess(1, "nemotron", "grpc-server", "c", 2 * GIB, 0, ns_pid=4732,
                             ns_ancestors=(4730, 4729, 7))
    stt = gpu.GpuProcess(2, "stt", "parakeet", "c", 400 << 20, GIB, ns_pid=5509, ns_ancestors=(7,))
    cards = gm.by_card(models, (_card("b70", 32 * GIB, (backend,)), _card("igpu", GIB // 2, (stt,))))
    assert [r.model for r in cards["b70"]["rows"]] == ["vega-nemotron-3-embed-1b"]
    assert [r.model for r in cards["igpu"]["rows"]] == ["stt-igpu"], "its own pid first"
    assert cards["unplaced"] == []



# ---- a card's process named by LocalAI's own list (the node, 2026-11-23:
# "pushed off the card: ld.so": a LocalAI backend's command line names no model) ----

def test_a_process_is_named_by_the_model_whose_backend_pid_it_is():
    from app.engines import gpu
    rows = [gm.ModelRow("vega-qwen3", "b", GIB, (), pid=42), gm.ModelRow("vega-medcpt", "b", GIB, (), pid=7)]
    own = gpu.GpuProcess(9, "llama-cpp-fallback", "llama-cpp-fallback", "localai", 1, 1, ns_pid=42)
    assert gm.process_name(own, rows) == "vega-qwen3"
    child = gpu.GpuProcess(10, "llama-cpp-fallback", "llama-cpp-fallback", "localai", 1, 1,
                           ns_pid=99, ns_ancestors=(98, 7))
    assert gm.process_name(child, rows) == "vega-medcpt", "a wrapper's model, by the nearest ancestor"


def test_a_process_no_model_names_says_its_program_and_container():
    from app.engines import gpu
    p = gpu.GpuProcess(9, "llama-cpp-fallback", "llama-cpp-fallback", "localai", 1, 1, ns_pid=5)
    assert gm.process_name(p, []) == "llama-cpp-fallback in localai"
    assert gm.process_name(gpu.GpuProcess(9, "ollama", "ollama", "host", 1, 1), None) == "ollama"
    named = gpu.GpuProcess(9, "MedCPT-Article-Encoder-f16", "llama-server", "6bedda131c5e", 1, 1)
    assert gm.process_name(named, []) == "MedCPT-Article-Encoder-f16", "a model its command line named"


def test_a_paged_model_shows_what_is_paged_and_a_parked_one_is_never_the_cpus():
    """Operator, 2026-12-03: "Models loaded: show also the paged ones; move
    the loaded models list before the Paging RAM section"."""
    from app.engines import gpu
    from app.surfaces import web
    system = {"loaded_models": [
        {"id": "vega-qwen3", "backend": "b", "size_vram": 3 * GIB, "process": {"pid": 41}},
        {"id": "vega-bge-m3", "backend": "b", "size_vram": 0, "process": {"pid": 52}, "state": "parked",
         "parked": {"size_host": 600 << 20, "size_vram_needed": 900 << 20}},
        {"id": "stt", "backend": "b", "size_vram": 0, "process": {"pid": 66}},
    ]}
    models = gm.panel(COLLECTIONS, get_json=lambda url: system)
    paged_proc = gpu.GpuProcess(9041, "m", "llama-server", "c", 3 * GIB, 2 * GIB, ns_pid=41)
    b70 = _card("0000:03:00.0", 32 * GIB, (paged_proc,))
    cards = gm.by_card(models, (b70,))
    rows = {r.model: r for r in cards["0000:03:00.0"]["rows"]}
    assert rows["vega-qwen3"].paged == 2 * GIB, "its process's buffers in host RAM"
    assert rows["vega-bge-m3"].paged == 600 << 20 and rows["vega-bge-m3"].parked, "parked: the card's, not the CPU's"
    assert [r.model for r in cards["cpu"]] == ["stt"], "no memory on a card and none paged: the processor's"
    body = web.TEMPLATES.get_template("_fragments/gpu.html").render(
        state="ok", url="x", devices=(b70,), notes=(), models=models, cards=cards, model_bar=gm.bar,
        governor=None, paging=lambda d: gpu.paging(d, {"total": 64 * GIB, "available": 40 * GIB}, 12 * GIB))
    assert "models · 2 loaded, 2 in RAM" in body and "<th>in RAM</th>" in body
    assert "600 MiB <span class=\"note\">parked</span>" in body
    assert body.index('id="gpu-models-0000:03:00.0"') < body.index("<b>Paging RAM ["), "before the Paging RAM"
    # and the Paging RAM section lists them (operator, 2026-12-06)
    paging = body[body.index("<b>Paging RAM ["):]
    assert "models in RAM · 2" in paging
    assert paging.index("vega-qwen3") < paging.index("vega-bge-m3"), "the largest first"
    assert "2.00 GiB" in paging and "600 MiB" in paging


def test_the_card_lists_the_weights_name_its_codex_states_not_the_served_name():
    """Operator, 2026-12-18: "Nemo 3.5.1 model is listed in the card as
    vega-nemotron-3-embed-1b" — the served entry kept its name when the 3.5.1
    weights were adopted in place; the Codex's label names what runs."""
    def codex(label):
        return NS(space=NS(encoder=NS(label=label)))
    cols = [NS(name="wikidata", codex=codex("nvidia/Nemotron 3.5.1 Embed 1B (f16 GGUF; vega-nemotron-3-embed-1b)"),
               embed=NS(url="http://nas:30286", model="vega-nemotron-3-embed-1b", query_url=None, query_model=None),
               reranker=None),
            NS(name="legi", codex=codex("nvidia/Nemotron 3.5.1 Embed 1B (f16 GGUF)"),
               embed=NS(url="http://nas:30286", model="vega-nemotron-3-embed-1b", query_url=None, query_model=None),
               reranker=None),
            NS(name="ann", codex=NS(space=None),
               embed=NS(url="http://nas:30286", model="vega-other", query_url=None, query_model=None), reranker=None)]
    assert gm.louise_names(cols) == {"vega-nemotron-3-embed-1b": "Nemotron 3.5.1 Embed 1B"}
    system = {"loaded_models": [{"id": "vega-nemotron-3-embed-1b", "backend": "b", "size_vram": GIB},
                                {"id": "vega-other", "backend": "b", "size_vram": GIB}]}
    rows = {r.model: r for r in gm.panel(cols, get_json=lambda u: system)["rows"]}
    assert rows["vega-nemotron-3-embed-1b"].shown == "Nemotron 3.5.1 Embed 1B"
    assert rows["vega-other"].shown == "vega-other", "no Codex names it: the served name"
    from pathlib import Path
    frag = (Path(__file__).parents[1] / "app/templates/_fragments/gpu.html").read_text()
    assert "<td>{{ r.model }}" not in frag and frag.count('title="served as {{ r.model }}">{{ r.shown }}') == 4
