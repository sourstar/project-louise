"""The cards a WSL2 host gives a container, read through AMD's `amdsmi`.

Docker Desktop on Windows has no DRM: the VM shows the card as /dev/dxg
only, so the probe's Linux sources (DRM sysfs, the driver's memory query,
per-process fdinfo, app/engines/gpu_pmu.py) find nothing. ROCm reaches the card
through WSL's bridge (librocdxg + the host's libdxcore), and AMD's own
library on top of it answers for the whole card (measured on the RX 9060 XT,
2026-12-18: a read under 1 ms; GFX activity 12–94 % while the worker
embedded, 2 % at rest):

- the card: its PCI address, AMD's market name, PCI vendor and device ids;
- its memory: `amdsmi_get_gpu_memory_total/usage(VRAM)`, bytes;
- its busy share: `amdsmi_get_gpu_activity()["gfx_activity"]`, the
  firmware's own average, like amdgpu's `gpu_busy_percent` (gpu_pmu.AmdgpuBusy).

WHAT IT CANNOT SAY: who. Under WSL every per-process field reads "N/A", so
a card read here has no processes, and its busy share includes whatever the
host's desktop draws on that card.

THE STANDARD, used rather than ours: AMD SMI (github.com/ROCm/amdsmi), the
library amd-smi and rocm-smi's successor are built on. It is not in Louise's
image: the probe runs where ROCm already is — on LocalAI's image, as the
Docker Desktop stack's `gpu-probe` service (deploy/localai-desktop/compose.yaml).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: the VM's bridge to the card; no other host is read through amdsmi
DXG = Path("/dev/dxg")


@dataclass(frozen=True)
class Card:
    pdev: str
    vendor_id: str
    device_id: str
    name: str | None
    vram_total: int | None
    vram_used: int | None


#: amdsmi once initialised; False once found missing; None before the first look
_AMDSMI: Any = None


def _lib() -> Any | None:
    """amdsmi, initialised once; None where there is no /dev/dxg or no
    library (every Linux host with DRM, every image without ROCm)."""
    global _AMDSMI
    if _AMDSMI is not None:
        return _AMDSMI or None
    _AMDSMI = False
    if not DXG.exists():
        return None
    try:
        import amdsmi  # type: ignore[import-not-found]
        amdsmi.amdsmi_init()
    except Exception:   # noqa: BLE001 — no library, no card: nothing to read
        return None
    _AMDSMI = amdsmi
    return amdsmi


def _hex(value: object) -> str:
    return str(value or "").strip().lower().removeprefix("0x")


def _bytes(fn, *args) -> int | None:
    try:
        n = int(fn(*args))
    except Exception:   # noqa: BLE001 — "N/A" under WSL for some fields
        return None
    return n if n >= 0 else None


def handles(lib: Any | None = None) -> list[tuple[str, Any]]:
    """(PCI address, handle) of every card amdsmi sees."""
    lib = lib or _lib()
    if lib is None:
        return []
    out = []
    try:
        for h in lib.amdsmi_get_processor_handles():
            out.append((str(lib.amdsmi_get_gpu_device_bdf(h)).lower(), h))
    except Exception:   # noqa: BLE001 — a library that cannot list has no card
        return []
    return out


def cards(lib: Any | None = None) -> list[Card]:
    lib = lib or _lib()
    if lib is None:
        return []
    out = []
    for pdev, h in handles(lib):
        try:
            asic = lib.amdsmi_get_gpu_asic_info(h)
        except Exception:   # noqa: BLE001
            asic = {}
        vram = lib.AmdSmiMemoryType.VRAM
        out.append(Card(pdev=pdev, vendor_id=_hex(asic.get("vendor_id")),
                        device_id=_hex(asic.get("device_id")),
                        name=(asic.get("market_name") or None),
                        vram_total=_bytes(lib.amdsmi_get_gpu_memory_total, h, vram),
                        vram_used=_bytes(lib.amdsmi_get_gpu_memory_usage, h, vram)))
    return out


@dataclass
class AmdsmiBusy:
    """A gpu_pmu.Source: the card's GFX activity, the firmware's average now."""
    lib: Any
    handle: Any
    kind: str = "amdsmi"

    def sample(self) -> dict[str, float] | None:
        try:
            pct = int(self.lib.amdsmi_get_gpu_activity(self.handle)["gfx_activity"])
        except Exception:   # noqa: BLE001 — "N/A", a failed read: this second has none
            return None
        return {"gfx": max(0, min(pct, 100)) / 100}


def sources(lib: Any | None = None) -> tuple[dict[str, AmdsmiBusy], dict[str, str]]:
    """Like gpu_pmu.sources: each amdsmi card's busy source."""
    lib = lib or _lib()
    if lib is None:
        return {}, {}
    return {pdev: AmdsmiBusy(lib, h) for pdev, h in handles(lib)}, {}


def enabled() -> bool:
    """Whether this probe reads its cards through amdsmi (a WSL2 host)."""
    return _lib() is not None
