"""The probe on a WSL2 host: the card through amdsmi (app/engines/gpu_amdsmi.py).

Docker Desktop has no DRM, only /dev/dxg; the probe there runs on LocalAI's
image (deploy/localai-desktop/Dockerfile.gpu-probe), which has amdsmi and no
Louise dependency — so its import path must need none.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.engines import gpu_amdsmi
from app.engines import gpu_probe

ROOT = Path(__file__).resolve().parents[1]


class FakeAmdsmi:
    """amdsmi's calls as the RX 9060 XT answered them under WSL (2026-12-18)."""
    AmdSmiMemoryType = SimpleNamespace(VRAM="vram")

    def __init__(self, activity: object = 42) -> None:
        self.activity = activity

    def amdsmi_get_processor_handles(self):
        return ["h0"]

    def amdsmi_get_gpu_device_bdf(self, h):
        return "0000:03:00.0"

    def amdsmi_get_gpu_asic_info(self, h):
        return {"market_name": "AMD Radeon RX 9060 XT", "vendor_id": "0x1002",
                "device_id": "0x7590"}

    def amdsmi_get_gpu_memory_total(self, h, kind):
        assert kind == "vram"
        return 17095983104

    def amdsmi_get_gpu_memory_usage(self, h, kind):
        return 12116008960

    def amdsmi_get_gpu_activity(self, h):
        if isinstance(self.activity, Exception):
            raise self.activity
        return {"gfx_activity": self.activity, "umc_activity": 0, "mm_activity": 0}


@pytest.fixture
def wsl(monkeypatch):
    fake = FakeAmdsmi()
    monkeypatch.setattr(gpu_amdsmi, "_AMDSMI", fake)
    monkeypatch.setattr(gpu_probe, "cards", lambda: [])
    return fake


def test_a_card_is_read_with_its_memory_in_bytes(wsl):
    [card] = gpu_amdsmi.cards()
    assert card == gpu_amdsmi.Card(pdev="0000:03:00.0", vendor_id="1002", device_id="7590",
                                   name="AMD Radeon RX 9060 XT",
                                   vram_total=17095983104, vram_used=12116008960)


@pytest.mark.parametrize("activity, expected", [(42, {"gfx": 0.42}), (130, {"gfx": 1.0}),
                                                ("N/A", None), (RuntimeError("x"), None)])
def test_the_busy_share_is_gfx_activity_and_a_bad_read_has_none(wsl, activity, expected):
    wsl.activity = activity
    found, why = gpu_amdsmi.sources()
    assert why == {} and found["0000:03:00.0"].kind == "amdsmi"
    assert found["0000:03:00.0"].sample() == expected


def test_without_dxg_or_library_there_is_no_card(monkeypatch, tmp_path):
    monkeypatch.setattr(gpu_amdsmi, "_AMDSMI", None)
    monkeypatch.setattr(gpu_amdsmi, "DXG", tmp_path / "no-dxg")
    assert not gpu_amdsmi.enabled()
    assert gpu_amdsmi.cards() == [] and gpu_amdsmi.sources() == ({}, {})


def test_the_snapshot_of_a_wsl_host_is_amdsmis_card_without_processes(wsl):
    snap = gpu_probe.snapshot()
    [dev] = snap.devices
    assert (dev.pdev, dev.driver, dev.name) == ("0000:03:00.0", "amdsmi", "AMD Radeon RX 9060 XT")
    assert (dev.vram_total, dev.vram_used, dev.processes) == (17095983104, 12116008960, ())
    assert any("not who holds it" in n for n in snap.notes)


def test_a_host_with_drm_cards_never_reads_amdsmi(wsl, monkeypatch):
    monkeypatch.setattr(gpu_probe, "cards", lambda: [Path("/sys/class/drm/card0")])
    assert gpu_probe.amdsmi_snapshot() is None


def test_the_busy_sampler_takes_amdsmis_figure(wsl, monkeypatch):
    monkeypatch.setattr(gpu_probe, "PROC", Path("/nonexistent-proc"))
    sampler = gpu_probe.busy_sampler()
    sampler.sample()
    [s] = sampler.since(None)["cards"]["0000:03:00.0"]
    assert (s["busy"], s["source"], s["processes"]) == (0.42, "amdsmi", [])


def test_the_probe_imports_nothing_but_the_standard_library_and_app():
    """LocalAI's image has Python and amdsmi, not Louise's dependencies.
    Counted from what the probe's own imports ADD: an interpreter may load a
    module of its distribution's before any of ours (Debian's
    /usr/lib/python3.12/sitecustomize.py), which is not the probe's."""
    code = ("import sys; sys.modules['httpx'] = None\n"
            "before = set(sys.modules)\n"
            "import app.engines.gpu_probe, app.engines.gpu_amdsmi, app.engines.gpu_pmu\n"
            "std = sys.stdlib_module_names\n"
            "bad = sorted({m.split('.')[0] for m, v in sys.modules.items() if v is not None and m not in before}\n"
            "             - set(std) - {'app'})\n"
            "print(','.join(b for b in bad if not b.startswith('_')))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                         text=True, check=True).stdout.strip()
    assert out == ""


def _device(driver: str):
    from app.engines.gpu import GpuDevice
    return GpuDevice(card="c", pdev="p", driver=driver, vendor_id="1002", device_id="7590",
                     vendor=None, name=None, vram_total=1, vram_used=0)


def test_a_wsl_host_shows_no_governor_it_could_never_run(monkeypatch):
    """Windows owns a WSL card's clock: "not running" there is no fault."""
    from app.engines import gpu
    monkeypatch.setattr(gpu, "governor", lambda: {"state": "absent"})
    assert gpu.governor_shown((_device("amdsmi"),)) is None
    assert gpu.governor_shown((_device("xe"),)) == {"state": "absent"}
    assert gpu.governor_shown(()) == {"state": "absent"}
    assert gpu.governor_shown(None) == {"state": "absent"}
    monkeypatch.setattr(gpu, "governor", lambda: {"state": "error", "error": "x"})
    assert gpu.governor_shown((_device("amdsmi"),))["state"] == "error"
