"""The System page's GPU panel (app/engines/gpu.py, /admin/system/gpu): the web
asks the probe over HTTP and never reads /proc itself."""
from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.store import config
from app.engines import gpu, spaces
from app.surfaces import web

ARC = gpu.GpuDevice(
    card="card0", pdev="0000:03:00.0", driver="xe", vendor_id="8086", device_id="e223",
    vendor="Intel Corporation", name="Battlemage G31 [Arc Pro B70]",
    vram_total=34242297856, vram_used=25730179072,
    processes=(gpu.GpuProcess(9317, "Qwen3-Embedding-4B-Q4_K_M", "llama-server",
                              "87f3fbd3e86a", 9586248 * 1024, 4103064 * 1024),
               gpu.GpuProcess(371292, "MedCPT-Article-Encoder-f16", "llama-server",
                              "6bedda131c5e", 416 * 1024, 423928 * 1024)))


@pytest.fixture
def client(isolated_config, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TOKEN", "sekrit")
    monkeypatch.setattr(spaces, "resolve_embed_model_hash", lambda *a: ("h", False))
    monkeypatch.setattr(web, "_ping", lambda url: True)
    from app.surfaces.api import app
    with TestClient(app) as c:
        c.headers["X-Admin-Token"] = "sekrit"
        yield c


def _probe(monkeypatch, snapshot: gpu.GpuSnapshot, busy: dict | None = None) -> list[str]:
    """The probe: /gpu answers the snapshot, /busy the samples given (none
    by default)."""
    asked: list[str] = []
    monkeypatch.setattr(config, "GPU_PROBE_URL", "http://gpu-probe:8080")

    def answer(url: str) -> dict:
        asked.append(url)
        if "/busy" in url:
            return {"period_s": 1.0, "now": 0.0, "cards": busy or {}}
        return gpu.to_json(snapshot)
    monkeypatch.setattr(gpu, "_get_json", answer)
    return asked


def test_the_panel_shows_the_card_its_memory_and_each_model(client, monkeypatch):
    asked = _probe(monkeypatch, gpu.GpuSnapshot(devices=(ARC,)))
    html = client.get("/admin/system/gpu").text
    assert asked[0] == "http://gpu-probe:8080/gpu"
    assert [u for u in asked[1:] if not u.startswith("http://gpu-probe:8080/busy?since=")] == []
    assert "Battlemage G31 [Arc Pro B70]" in html and "Intel Corporation" in html
    # the node's figures, 2026-09-18: the driver's own used, and free from it
    # compact (operator, 2026-12-03): used/total; the free is in the legend
    assert "VRAM 23.96/31.89 GiB" in html and "free 7.93 GiB" in html
    assert "sum of the models" not in html
    # what the models hold, and what the driver counts and no process shown holds
    assert f"models {gpu.size((9586248 + 416) * 1024)}" in html
    unattributed = 25730179072 - (9586248 + 416) * 1024
    assert f"no model shown {gpu.size(unattributed)}" in html
    # operator, 2026-11-11: "Remove the 'memory by model' section, it is totally useless"
    assert "memory by model" not in html and 'id="gpu-processes-' not in html
    assert not re.findall(r"<tr><td title=\"llama-server\">", html), "no per-process rows"


def test_without_the_drivers_count_used_is_the_processes_sum(client, monkeypatch):
    from dataclasses import replace
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(replace(ARC, vram_used=None),),
                                        notes=("card0: the driver reports used memory "
                                               "only to CAP_PERFMON",)))
    html = client.get("/admin/system/gpu").text
    assert "sum of the models" in html and "CAP_PERFMON" in html
    assert '<span class="swatch unattributed"></span>no model shown' not in html
    assert f"VRAM {gpu.gib_of((9586248 + 416) * 1024, ARC.vram_total)}" in html


def test_a_card_whose_memory_is_not_read_says_so(client, monkeypatch):
    from dataclasses import replace
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(replace(
        ARC, driver="i915", vram_total=None, vram_used=None, processes=()),)))
    assert "VRAM not read for the i915 driver" in client.get("/admin/system/gpu").text


def test_unset_says_there_is_no_probe(client, monkeypatch):
    monkeypatch.setattr(config, "GPU_PROBE_URL", "")
    monkeypatch.setattr(gpu, "_get_json", lambda url: pytest.fail("nothing to ask"))
    assert "GPU_PROBE_URL is unset" in client.get("/admin/system/gpu").text


def test_an_unreachable_probe_is_the_panels_state_not_the_pages(client, monkeypatch):
    monkeypatch.setattr(config, "GPU_PROBE_URL", "http://gpu-probe:8080")

    def refused(url):
        raise httpx.ConnectError("connection refused")
    monkeypatch.setattr(gpu, "_get_json", refused)
    r = client.get("/admin/system/gpu")
    assert r.status_code == 200
    assert "unreachable" in r.text and "ConnectError: connection refused" in r.text


def test_the_system_page_loads_the_panel_and_names_the_probe(client, monkeypatch):
    monkeypatch.setattr(config, "GPU_PROBE_URL", "http://gpu-probe:8080")
    page = client.get("/admin/system").text
    assert 'hx-get="/admin/system/gpu"' in page
    assert web._effective_config()["tier1"]["GPU_PROBE_URL"] == "http://gpu-probe:8080"


def test_the_panel_is_an_admin_route(client):
    del client.headers["X-Admin-Token"]
    assert client.get("/admin/system/gpu").status_code == 401


@pytest.mark.parametrize("n,text", [(None, "—"), (512, "512 B"), (416 * 1024, "416 KiB"),
                                    (272148 * 1024, "266 MiB"), (34242297856, "31.89 GiB")])
def test_sizes_are_in_the_drivers_binary_units(n, text):
    assert gpu.size(n) == text


def test_nothing_but_the_probe_imports_the_probe():
    """The reader of the host's processes stays in its own container: no
    module the web or the worker loads may import it."""
    app_dir = Path(__file__).resolve().parents[1] / "app"
    importers = [
        str(p.relative_to(app_dir)) for p in app_dir.rglob("*.py")
        if p.name != "gpu_probe.py" and any(
            re.match(r"\s*(from|import)\s", line) and "gpu_probe" in line
            for line in p.read_text(encoding="utf-8").splitlines())]
    assert importers == []


def test_a_model_pushed_off_the_card_is_logged_never_shown_on_the_page(client, monkeypatch):
    """2026-09-20: another container took 21 GiB of the card, the driver moved
    every resident model's buffers to host RAM without an error to anyone,
    and two models died. The page named it until 2026-12-01 (operator: "This
    is something that belongs to logging"): the keeper logs it once when it
    happens and once when it ends; the page says nothing of it."""
    from app.engines import resident
    qwen, medcpt = ARC.processes
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(ARC,)))
    assert "pushed off the card" not in client.get("/admin/system/gpu").text
    said: list[tuple[str, str]] = []
    monkeypatch.setattr(resident, "_say", lambda level, text: said.append((level, text)))
    monkeypatch.setattr(resident, "_pushed_said", {})
    # MedCPT: 416 KiB on the card, 414 MiB in host RAM — pushed out; Qwen is not
    assert medcpt.pushed_out and not qwen.pushed_out
    resident._say_pushed_off((ARC,))
    resident._say_pushed_off((ARC,))                    # once, not at every beat
    assert [lvl for lvl, _ in said] == ["warn"]
    assert "MedCPT-Article-Encoder-f16" in said[0][1] and "Qwen3" not in said[0][1]
    from dataclasses import replace
    resident._say_pushed_off((replace(ARC, processes=(qwen,)),))
    assert said[-1][0] == "info" and "back on the card" in said[-1][1]


def test_a_few_mib_of_buffers_in_host_ram_is_not_a_model_pushed_out():
    small = gpu.GpuProcess(1, "probe", "python", "host", vram=0, host=64 << 20)
    assert not small.pushed_out, "every GPU client keeps some buffers in host memory"
    assert gpu.GpuProcess(2, "chat", "llama-server", "ix-localai-localai-1", vram=476 << 10,
                          host=7403 << 20).pushed_out, "the node, 2026-09-20"


def test_a_probe_one_deploy_ahead_of_the_web_is_still_read():
    snap = gpu.to_json(gpu.GpuSnapshot(devices=(ARC,)))
    snap["devices"][0]["processes"][0]["a_field_from_the_future"] = 1
    back = gpu.from_json(snap)
    assert back.devices[0].processes[0].pid == 9317
    old = gpu.to_json(gpu.GpuSnapshot(devices=(ARC,)))
    for p in old["devices"][0]["processes"]:
        del p["ram"], p["mapped"]                       # a probe one deploy BEHIND
    assert gpu.from_json(old).devices[0].processes[0].ram is None


# ---- the bar without LocalAI's count ----------------------------------------------------

def test_the_bar_says_what_the_processes_hold_and_what_no_process_shown_holds(client, monkeypatch):
    """Where LocalAI gives no count per model, the bar is the processes the probe
    read, what the driver counts beyond them, and what is free — no model
    container is singled out (the model pool, which was, retired on 2026-10-09)."""
    from dataclasses import replace
    qwen = gpu.GpuProcess(1, "qwen", "llama-server", "ix-localai-localai-1", vram=8 << 30, host=0)
    other = gpu.GpuProcess(2, "x", "comfy", "ix-comfyui-1", vram=4 << 30, host=0)
    arc = replace(ARC, processes=(qwen, other), vram_total=32 << 30, vram_used=16 << 30)
    shares = arc.shares()
    assert round(shares["processes"], 1) == 37.5 and round(shares["unattributed"], 1) == 12.5
    assert round(shares["free"], 1) == 50.0


def test_the_card_is_broken_down_by_model_louise_or_other(client, monkeypatch):
    """Operator, 2026-10-12: the panel lists every model on the card as
    Louise's or another's, from LocalAI's own count (app/engines/gpu_models.py)."""
    from dataclasses import replace

    from app.engines import gpu_models
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(replace(ARC, processes=()),)))
    monkeypatch.setattr(config, "CHAT_URL", "http://nas:30286/v1")
    monkeypatch.setattr(config, "CHAT_MODEL", "louise-chat-qwen3-8b")
    monkeypatch.setattr(gpu_models, "_get_json", lambda url: {"loaded_models": [
        {"id": "louise-chat-qwen3-8b", "backend": "intel-sycl-f16-llama-cpp", "size_vram": 7 << 30},
        {"id": "flux-dev", "backend": "stablediffusion-ggml", "size_vram": 6 << 30}]})
    html = client.get("/admin/system/gpu").text
    assert '<span class="swatch louise"></span><div class="use">chat</div>' in html
    assert "flux-dev" in html and "other models 6.00 GiB" in html
    assert "outside LocalAI" in html


def test_a_model_is_shown_on_its_own_card_and_the_cpu_has_a_card(client, monkeypatch):
    """Operator, 2026-11-11: each GPU card's models under "models", and a CPU
    card with the models loaded there (app/engines/gpu_models.py `by_card`)."""
    from dataclasses import replace

    from app.engines import gpu_models
    igpu = gpu.GpuDevice(card="card1", pdev="0000:c5:00.0", driver="amdgpu", vendor_id="1002",
                         device_id="13c0", vendor="AMD", name="Radeon 610M",
                         vram_total=516 << 20, vram_used=400 << 20,
                         processes=(gpu.GpuProcess(5005, "parakeet", "parakeet", "localai",
                                                   300 << 20, 0, ns_pid=77),))
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(replace(ARC, processes=()), igpu)))
    monkeypatch.setattr(config, "CHAT_URL", "http://nas:30286/v1")
    monkeypatch.setattr(config, "CHAT_MODEL", "louise-chat-qwen3-8b")
    monkeypatch.setattr(gpu_models, "_get_json", lambda url: {"loaded_models": [
        {"id": "louise-chat-qwen3-8b", "backend": "intel-sycl-f16-llama-cpp", "size_vram": 7 << 30},
        {"id": "stt-igpu", "backend": "vulkan-parakeet-cpp", "size_vram": 300 << 20, "process": {"pid": 77}},
        {"id": "stt-cpu", "backend": "intel-sycl-f16-parakeet-cpp", "size_vram": 0, "process": {"pid": 66}}]})
    html = client.get("/admin/system/gpu").text
    b70, radeon, cpu = html.index("Arc Pro B70"), html.index("Radeon 610M"), html.index("<b>CPU</b>")
    unknown = html.index("<b>GPU, card not known</b>")
    assert b70 < radeon < html.index("stt-igpu") < cpu < html.index("stt-cpu") < unknown \
        < html.index("louise-chat-qwen3-8b"), "the chat's backend is on no card the probe read: no guess"
    assert 'id="gpu-models-0000:c5:00.0" data-keep-open' in html and 'id="cpu-models" data-keep-open' in html
    assert 'id="unplaced-models" data-keep-open' in html
    assert html.count("models · 1 loaded") == 3


def test_an_integrated_card_s_models_in_shared_ram_are_never_pushed_off(client, monkeypatch):
    """Operator, 2026-11-11: "Radeon 610M igpu, the only model loaded is
    marked as pushed off the card, because it is in RAM". An integrated card's
    memory IS the system's RAM: its buffers there are where they belong."""
    from dataclasses import replace
    stt = gpu.GpuProcess(41, "parakeet-cpp-multilingual-diarization-speakers-igpu", "parakeet",
                         "ix-localai-localai-1", vram=12 << 20, host=1900 << 20)
    assert stt.pushed_out, "by the dedicated card's rule it would be"
    igpu = gpu.GpuDevice(card="card1", pdev="0000:0e:00.0", driver="amdgpu", vendor_id="1002",
                         device_id="164e", vendor="AMD", name="Radeon 610M", vram_total=512 << 20,
                         vram_used=40 << 20, processes=(stt,), integrated=True)
    assert not igpu.pushed_off(stt) and igpu.pushed_off_processes == ()
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(igpu,)))
    html = client.get("/admin/system/gpu").text
    assert "pushed off the card" not in html
    # a dedicated card, or one that could not say, keeps the rule
    for integrated in (False, None):
        card = replace(igpu, integrated=integrated)
        assert card.pushed_off(stt)
    back = gpu.from_json(gpu.to_json(gpu.GpuSnapshot(devices=(igpu,))))
    assert back.devices[0].integrated is True


def test_a_web_one_deploy_behind_reads_a_device_field_it_does_not_know():
    snap = gpu.to_json(gpu.GpuSnapshot(devices=(ARC,)))
    snap["devices"][0]["a_device_field_from_the_future"] = 1
    assert gpu.from_json(snap).devices[0].card == ARC.card


def test_the_memory_legend_is_one_entry_a_line(client, monkeypatch):
    """Operator, 2026-11-11: "System tab: the memory occupation legend, one
    entry per line"."""
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(ARC,)))
    html = client.get("/admin/system/gpu").text
    legend = re.search(r'<div class="legend note">(.*?)</div></div>', html, re.DOTALL).group(1)
    entries = re.findall(r'<div><span class="swatch [a-z]+"></span>[^<]+</div>', legend + "</div>")
    assert len(entries) >= 2 and entries[0].startswith("<div>")



def test_a_localai_backend_pushed_off_is_named_by_its_model_never_its_loader(monkeypatch):
    """The operator, 2026-11-23: "pushed off the card: ld.so". LocalAI starts
    its backends through their loader and gives the model by RPC: the log line
    names the model LocalAI last listed at that backend's pid."""
    from dataclasses import replace

    from app.engines import model_load, resident
    off = gpu.GpuProcess(371292, "llama-cpp-fallback", "llama-cpp-fallback", "localai",
                         416 * 1024, 423928 * 1024, ns_pid=301)
    said: list[tuple[str, str]] = []
    monkeypatch.setattr(resident, "_say", lambda level, text: said.append((level, text)))
    monkeypatch.setattr(resident, "_pushed_said", {})
    monkeypatch.setattr(model_load, "_anchor", {("http://nas:30286", "vega-medcpt-article"): (301, 416 * 1024, 0.0, 0.0)})
    resident._say_pushed_off((replace(ARC, processes=(ARC.processes[0], off)),))
    assert len(said) == 1 and "vega-medcpt-article" in said[0][1]
    assert "ld.so" not in said[0][1] and "llama-cpp-fallback" not in said[0][1]


def test_a_second_bar_shows_the_cards_paging_in_system_ram(client, monkeypatch, tmp_path):
    """Operator, 2026-12-01: "below the bar with the actual memory of the GPU,
    I want a second bar showing the paging in the system RAM"."""
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(ARC,)))
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:       64000000 kB\nMemFree:  1 kB\nMemAvailable:   40000000 kB\n")
    monkeypatch.setattr(gpu, "host_memory", lambda: _real_host_memory(str(meminfo)))
    html = client.get("/admin/system/gpu").text
    paged = (4103064 + 423928) * 1024
    assert '<div class="gpu-bar whose paging"' in html
    # compact (operator, 2026-12-03: "RAM 0.94/12 GiB"): paged against the floor, the rest in its title
    ram = f">RAM {gpu.gib_of(paged, 64000000 * 1024 - (12 << 30))}</div>"
    assert ram in html and f"system RAM {gpu.size(64000000 * 1024)}, {gpu.size(40000000 * 1024)} available" in html
    # the bar comes BELOW the card's VRAM bar
    assert html.index("VRAM 23.96/31.89 GiB") < html.index(ram)
    # tagged as the card is, with the host's CPU, and with the VRAM bar's
    # legend below it (operator, 2026-12-01)
    tag = f"<b>Paging RAM [{gpu.cpu_model() or 'CPU'}]</b>"
    assert tag in html and html.index(tag) < html.index('<div class="gpu-bar whose paging"')
    legend = html[html.index('<div class="gpu-bar whose paging"'):]
    legend = legend[legend.index('<div class="legend note">'):legend.index(ram)]
    assert f"held in RAM for the card {gpu.size(paged)}" in legend and "the rest in use" in legend
    assert f"available {gpu.size(40000000 * 1024)}" in legend and 'swatch paged' in legend


def test_the_ram_lines_scale_is_the_hosts_ram_less_the_floor():
    """Operator, 2026-12-03: "Use total RAM - floor: RAM 0.94/49.89 GiB"."""
    floor = 12 << 30
    host = {"total": int(61.89 * (1 << 30)), "available": 28 << 30}
    assert gpu.paging(ARC, host, floor)["scale"] == host["total"] - floor
    assert gpu.gib_of(943 * (1 << 20) + 20 * (1 << 20), host["total"] - floor) == "0.94/49.89 GiB"
    assert gpu.paging(ARC, host, None)["scale"] == host["total"], "no floor: the whole RAM"


def test_the_compact_figure():
    assert gpu.gib_of(943 << 20, 12 << 30) == "0.92/12 GiB"
    assert gpu.gib_of(int(26.36 * (1 << 30)), int(31.89 * (1 << 30))) == "26.36/31.89 GiB"
    assert gpu.gib_of(None, 12 << 30) == "—/12 GiB" and gpu.gib_of(0, 1 << 30) == "0/1 GiB"


def test_the_cpu_model_is_read_from_cpuinfo(tmp_path):
    f = tmp_path / "cpuinfo"
    f.write_text("processor\t: 0\nvendor_id\t: AuthenticAMD\nmodel name\t: AMD Ryzen 9  9950X 16-Core Processor\n")
    assert gpu.cpu_model(str(f)) == "AMD Ryzen 9 9950X", "its name, not its description (operator, 2026-12-03)"
    for full, short in (("AMD Ryzen 5 7600 6-Core Processor", "AMD Ryzen 5 7600"),
                        ("Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz", "Intel Core i7-8700K"),
                        ("AMD EPYC 7763 64-Core Processor", "AMD EPYC 7763"),
                        ("Intel(R) Xeon(R) Gold 6338 CPU", "Intel Xeon Gold 6338"),
                        ("Apple M2", "Apple M2")):
        assert gpu.short_cpu(full) == short, full
    assert gpu.cpu_model(str(tmp_path / "none")) is None


_real_host_memory = gpu.host_memory


def test_the_paging_figures_and_who_gets_none(tmp_path):
    host = {"total": 100 << 30, "available": 60 << 30}
    pg = gpu.paging(ARC, host, floor=8 << 30)
    paged = (4103064 + 423928) * 1024
    assert pg["paged"] == paged and pg["floor"] == 8 << 30
    assert abs(pg["paged_pct"] - 100.0 * paged / (100 << 30)) < 1e-9
    assert abs(pg["other_pct"] - 100.0 * ((40 << 30) - paged) / (100 << 30)) < 1e-9
    from dataclasses import replace
    assert gpu.paging(replace(ARC, integrated=True), host) is None, "an integrated card's RAM is its own"
    assert gpu.paging(ARC, None) is None
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:  2048 kB\nMemAvailable: 1024 kB\n")
    assert gpu.host_memory(str(meminfo)) == {"total": 2048 * 1024, "available": 1024 * 1024}
    assert gpu.host_memory(str(tmp_path / "none")) is None


# ---- the card's busy over the last 60 s, beside its power and clock ---------

def _sample(busy, dt=1.0):
    return {"t": 0.0, "dt": dt, "busy": busy, "source": "pmu", "engines": {}, "processes": []}


def test_recent_busy_is_weighted_by_the_seconds_each_sample_covers():
    got = gpu.recent_busy({"cards": {"0000:03:00.0": [
        _sample(1.0, 1.0), _sample(0.0, 3.0),      # a stalled probe's long second counts 3
        _sample(None, 1.0), _sample(0.5, None),    # a blind second, a baseline: no figure
    ]}})
    assert got == {"0000:03:00.0": (0.25, 4.0)}


def test_a_card_with_no_figure_is_left_out_never_zero():
    assert gpu.recent_busy({"cards": {"0000:03:00.0": [_sample(None), _sample(0.4, None)]}}) == {}
    assert gpu.recent_busy({}) == {}


def test_an_unreachable_probe_gives_no_recent_busy(monkeypatch):
    def refused(url):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(gpu, "_get_json", refused)
    assert gpu.recent_busy_of("http://gpu-probe:8080", 1000.0) == {}
    assert gpu.recent_busy_of("", 1000.0) == {}


def test_the_card_line_shows_its_busy_over_the_last_60_s(client, monkeypatch):
    """Operator, 2026-12-22: "Calculate busy over the last 60 seconds" — the
    10-minute figure beside a power of the last seconds read as 91 % busy at
    12 W with the clock idle."""
    from dataclasses import replace
    card = replace(ARC, sensors=gpu.GpuSensors(fans=(436,), temps=(("pkg", 50.0),),
                                               power_w=12.0, power_cap_w=230.0, clock_mhz=0))
    asked = _probe(monkeypatch, gpu.GpuSnapshot(devices=(card,)),
                   busy={"0000:03:00.0": [_sample(0.0)] * 50 + [_sample(0.3)] * 10})
    html = client.get("/admin/system/gpu").text
    assert any(u.startswith("http://gpu-probe:8080/busy?since=") for u in asked)
    assert "12 W of 230 W cap" in html and "clock idle" in html
    assert "busy 5 % over 60 s" in html


def test_without_a_figure_the_card_line_shows_no_busy(client, monkeypatch):
    from dataclasses import replace
    card = replace(ARC, sensors=gpu.GpuSensors(power_w=12.0, clock_mhz=0))
    _probe(monkeypatch, gpu.GpuSnapshot(devices=(card,)), busy={"0000:03:00.0": [_sample(None)]})
    assert "% over 60 s" not in client.get("/admin/system/gpu").text
