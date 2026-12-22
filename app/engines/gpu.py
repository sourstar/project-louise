"""The System page's GPU panel: each card's memory and every process's share.

The figures are read by app/engines/gpu_probe.py, which runs in a container of its
own — the one Louise process that may see the host's processes — and the
web asks it over HTTP (GPU_PROBE_URL), never reading /proc itself. This
module is the half both sides share: the snapshot's shape and JSON, the
figures the page derives from it, and the web's bounded fetch.
"""
from __future__ import annotations

import re
from contextlib import closing
from dataclasses import asdict, dataclass, fields
from pathlib import Path


#: the fetch's bound: the panel reloads every 5 s and must never hold a
#: worker thread of the web on a probe that is gone
TIMEOUT_S = 1.5


@dataclass(frozen=True)
class GpuProcess:
    """One process's buffers on one card, summed over its DRM clients."""
    pid: int
    label: str        # what it serves, read from its command line
    command: str      # the executable's name
    container: str    # the container's hostname or short id; "host" outside one
    vram: int         # bytes resident in the card's memory
    host: int         # bytes of its GPU buffers held in host RAM (GTT, system)
    # The process's OWN host memory, split the way the kernel splits it
    # (/proc/<pid>/status). `ram` is what it owns: anonymous and shared memory.
    # `mapped` is pages of FILES it has mapped — the model file, libraries —
    # that are in the page cache now: the kernel takes them back at will, so
    # they are nobody's occupancy, and adding them to `ram` is what made a
    # freshly loaded model look as large as its file (operator, 2026-09-20:
    # "separate real RAM occupancy from memory mapped RAM"). None = not read.
    ram: int | None = None
    mapped: int | None = None
    #: the pid as the process's OWN namespace numbers it (`NSpid`'s last
    #: field, /proc/<pid>/status): what LocalAI's `/system` gives as a
    #: backend's pid, so a model can be told on which card it is
    #: (app/engines/resident.py, docs/notes/stt-on-igpu.md). None = not read.
    ns_pid: int | None = None
    #: its parents' pids in the same namespace, nearest first: a model whose
    #: LocalAI pid is a wrapper's is placed by its child (gpu_probe.ns_ancestors)
    ns_ancestors: tuple[int, ...] = ()

    #: below this nothing is said: every GPU process keeps a few MiB of buffers
    #: in host memory by design
    PUSHED_OUT_FLOOR = 256 << 20

    @property
    def pushed_out(self) -> bool:
        """MORE of its GPU buffers are in host RAM than on the card: the card
        was overcommitted and the driver moved them out (seen twice on `xe`,
        2026-09-18 and 2026-09-20 — silently, with no error to anyone). It
        still answers, slower, and that host RAM is REAL."""
        return self.host >= self.PUSHED_OUT_FLOOR and self.host > self.vram


@dataclass(frozen=True)
class GpuSensors:
    """What the card's hwmon says: its fans (RPM), its temperatures (°C, by
    the driver's label: pkg, vram), its power over the last interval (W),
    and its power cap (W); and its clock now and at most (MHz, 0 = idle).
    The xe driver exposes the fan read-only; nothing here writes
    (docs/notes/scheduling.md §12, the stuck-fan issue)."""
    fans: tuple[int, ...] = ()
    temps: tuple[tuple[str, float], ...] = ()
    power_w: float | None = None
    power_cap_w: float | None = None
    clock_mhz: int | None = None
    clock_max_mhz: int | None = None

    def temp(self, label: str) -> float | None:
        return next((t for name, t in self.temps if name == label), None)


@dataclass(frozen=True)
class GpuDevice:
    card: str
    pdev: str
    driver: str
    vendor_id: str
    device_id: str
    vendor: str | None
    name: str | None
    vram_total: int | None
    vram_used: int | None    # the driver's own count; None where it gives none
    processes: tuple[GpuProcess, ...] = ()
    sensors: GpuSensors | None = None
    #: part of the processor (an APU, an integrated Intel card): its memory is
    #: the system's RAM, so its buffers there are where they belong (operator,
    #: 2026-11-11: the Radeon 610M's only model was shown "pushed off the
    #: card"). None = the driver was not asked or could not say.
    integrated: bool | None = None

    def pushed_off(self, p: GpuProcess) -> bool:
        """`p.pushed_out`, on a card with memory of its own to be pushed off."""
        return p.pushed_out and not self.integrated

    @property
    def pushed_off_processes(self) -> tuple[GpuProcess, ...]:
        return tuple(p for p in self.processes if self.pushed_off(p))

    @property
    def attributed(self) -> int:
        return sum(p.vram for p in self.processes)

    @property
    def used(self) -> int | None:
        """The driver's count, else the processes' sum (on the node the two
        differed by 25 MB of 25.7 GB, 2026-09-18)."""
        if self.vram_total is None:
            return None
        return self.vram_used if self.vram_used is not None else self.attributed

    @property
    def free(self) -> int | None:
        used = self.used
        return None if used is None or self.vram_total is None else max(0, self.vram_total - used)

    @property
    def used_pct(self) -> float:
        used = self.used
        return 0.0 if not self.vram_total or used is None else min(100.0, 100.0 * used / self.vram_total)

    @property
    def unattributed(self) -> int:
        """What the driver counts and no process holds: its own buffers, and
        the processes the probe may not read."""
        return 0 if self.vram_used is None else max(0, self.vram_used - self.attributed)

    def share(self, bytes_: int) -> float:
        return 0.0 if not self.vram_total else 100.0 * bytes_ / self.vram_total

    @property
    def paged(self) -> int:
        """The card's buffers held in SYSTEM RAM (the driver's GTT, each
        process's `host`): what paging put there, beside the few MiB a
        process keeps there by design."""
        return sum(p.host for p in self.processes)

    def shares(self) -> dict[str, float]:
        """The bar, in per cent of the card: what the processes shown hold, what
        the driver counts and no process shown holds, and what is free."""
        out = {"processes": self.share(self.attributed),
               "unattributed": self.share(self.unattributed)}
        out["free"] = max(0.0, 100.0 - sum(out.values())) if self.vram_total else 0.0
        return out


@dataclass(frozen=True)
class GpuSnapshot:
    devices: tuple[GpuDevice, ...]
    notes: tuple[str, ...] = ()


def to_json(snapshot: GpuSnapshot) -> dict:
    return asdict(snapshot)


#: a probe one deploy ahead of the web may send a field this web does not know
_PROCESS_FIELDS = frozenset(f.name for f in fields(GpuProcess))
_DEVICE_FIELDS = frozenset(f.name for f in fields(GpuDevice))

def from_json(data: dict) -> GpuSnapshot:
    def sensors(s):
        if not s:
            return None
        return GpuSensors(fans=tuple(s.get("fans", ())),
                          temps=tuple((n, t) for n, t in s.get("temps", ())),
                          power_w=s.get("power_w"), power_cap_w=s.get("power_cap_w"),
                          clock_mhz=s.get("clock_mhz"), clock_max_mhz=s.get("clock_max_mhz"))
    return GpuSnapshot(
        devices=tuple(
            GpuDevice(**{**{k: v for k, v in d.items() if k in _DEVICE_FIELDS},
                         "processes": tuple(GpuProcess(**{k: (tuple(v) if k == "ns_ancestors" else v)
                                                          for k, v in p.items() if k in _PROCESS_FIELDS})
                                                 for p in d.get("processes", ())),
                         "sensors": sensors(d.get("sensors"))})
            for d in data.get("devices", ())),
        notes=tuple(data.get("notes", ())))


# ---- the card's sensors (hwmon) ---------------------------------------------

def _num(path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def hwmon_dir(device_dir) -> Path | None:
    """The card's hwmon directory under its PCI device (hwmon/hwmonN — the N
    changes across boots, so it is found, never configured)."""
    try:
        found = sorted(Path(device_dir, "hwmon").iterdir())
    except OSError:
        return None
    return found[0] if found else None


def energy_uj(hwmon) -> int | None:
    """The card's energy counter in microjoules: the one labelled `card`,
    else the first. Power is its difference over time."""
    if hwmon is None:
        return None
    first = None
    for e in sorted(hwmon.glob("energy*_input")):
        label = (e.with_name(e.name.replace("_input", "_label")))
        value = _num(e)
        if value is None:
            continue
        if first is None:
            first = value
        try:
            if label.read_text().strip() == "card":
                return value
        except OSError:
            pass
    return first


def gt_clock(device_dir) -> tuple[int | None, int | None]:
    """The xe card's clock now and at most, in MHz: its first GT's
    `act_freq` (0 while the GT sleeps) and `rp0_freq`. The first GT is the
    render and compute one (on the Arc Pro B70, gt0 up to 2,800 MHz; gt1 is
    media, up to 1,500). (None, None) for a driver without these files."""
    freq = Path(device_dir, "tile0", "gt0", "freq0")
    return _num(freq / "act_freq"), _num(freq / "rp0_freq")


def read_sensors(hwmon, *, power_w: float | None = None,
                 clock: tuple[int | None, int | None] = (None, None)) -> GpuSensors | None:
    """The card's fans, temperatures and power cap from its hwmon; the power
    over an interval and the clock (`gt_clock`) are the caller's."""
    if hwmon is None:
        return None
    fans = tuple(v for v in (_num(f) for f in sorted(hwmon.glob("fan*_input"))) if v is not None)
    temps = []
    for t in sorted(hwmon.glob("temp*_input")):
        value = _num(t)
        if value is None:
            continue
        try:
            label = t.with_name(t.name.replace("_input", "_label")).read_text().strip()
        except OSError:
            label = t.name.removesuffix("_input")
        temps.append((label, value / 1000.0))
    cap = _num(hwmon / "power1_cap")
    return GpuSensors(fans=fans, temps=tuple(temps), power_w=power_w,
                      power_cap_w=None if cap is None else cap / 1e6,
                      clock_mhz=clock[0], clock_max_mhz=clock[1])


def size(n: int | None) -> str:
    """Binary units, as the driver counts: '23.96 GiB', '266 MiB'."""
    if n is None:
        return "—"
    for unit, scale, digits in (("GiB", 1 << 30, 2), ("MiB", 1 << 20, 0), ("KiB", 1 << 10, 0)):
        if n >= scale:
            return f"{n / scale:.{digits}f} {unit}"
    return f"{n} B"


def gib_of(used: int | None, total: int | None) -> str:
    """THE COMPACT FIGURE (operator, 2026-12-03: "VRAM 26.36/31.89 GiB",
    "RAM 0.94/12 GiB"): `used/total` in GiB, two decimals, trailing zeros
    dropped; "—" for a side not read."""
    def g(n: int | None) -> str:
        return "—" if n is None else (f"{n / (1 << 30):.2f}".rstrip("0").rstrip(".") or "0")
    return f"{g(used)}/{g(total)} GiB"


def _get_json(url: str) -> dict:
    """Split out so tests stub the network without patching httpx, which
    TestClient itself runs on."""
    # imported here: the probe imports this module on LocalAI's image, which
    # has no httpx (app/engines/gpu_amdsmi.py, the Docker Desktop stack's gpu-probe)
    import httpx
    response = httpx.get(url, timeout=TIMEOUT_S)
    response.raise_for_status()
    return response.json()


def busy_since(url: str, since: float | None) -> dict:
    """The probe's busy samples after `since` (GET /busy, app/engines/gpu_busy.py)
    — for the worker's card recorder (app/rage/card_record.py). Bounded like the
    panel's fetch; raises what the fetch raised."""
    query = "" if since is None else f"?since={since:.3f}"
    return _get_json(url.rstrip("/") + "/busy" + query)


#: THE CARD'S BUSY NOW (operator, 2026-12-22: "Calculate busy over the last
#: 60 seconds"), beside its power and clock: the throughput line's figure is
#: the last 10 minutes' (app/rage/bench.py `NOW_S`, read every 300 s), which
#: next to a power of the last seconds read as a contradiction — 91 % busy
#: at 12 W with the clock idle
RECENT_BUSY_S = 60.0


def recent_busy(samples: dict) -> dict[str, tuple[float, float]]:
    """Each card's mean busy share over the samples given (GET /busy's
    answer), weighted by the seconds each covers: {pdev: (busy, seconds)}.
    A sample with no figure (a baseline, a blind card: `busy` or `dt` None)
    covers nothing — unknown is never 0; a card none of whose samples has a
    figure is left out."""
    out: dict[str, tuple[float, float]] = {}
    for pdev, rows in (samples.get("cards") or {}).items():
        busy_s = seconds = 0.0
        for s in rows or ():
            b, dt = s.get("busy"), s.get("dt")
            if b is None or not dt or dt <= 0:
                continue
            busy_s += float(b) * float(dt)
            seconds += float(dt)
        if seconds > 0:
            out[pdev] = (busy_s / seconds, seconds)
    return out


def recent_busy_of(url: str, now: float, window_s: float = RECENT_BUSY_S) -> dict[str, tuple[float, float]]:
    """`recent_busy` over the probe's last `window_s`; {} where the probe
    has no sampler or cannot be asked (the panel shows what it can)."""
    if not url:
        return {}
    try:
        return recent_busy(busy_since(url, now - window_s))
    except Exception:   # noqa: BLE001 — telemetry never fails a page
        return {}


def host_memory(meminfo: str = "/proc/meminfo") -> dict[str, int] | None:
    """The host's RAM, `{total, available}` in bytes (a container reads the
    host's /proc/meminfo), or None where it cannot be read."""
    got: dict[str, int] = {}
    try:
        with open(meminfo, encoding="ascii") as f:
            for line in f:
                key, _, rest = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    got[key] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    if "MemTotal" not in got:
        return None
    return {"total": got["MemTotal"], "available": got.get("MemAvailable", 0)}


_cpu_model: dict[str, str | None] = {}


def short_cpu(name: str) -> str:
    """The CPU's name without its trailing description (operator,
    2026-12-03: "AMD Ryzen 5 7600 6-Core Processor" is "AMD Ryzen 5 7600"):
    the core count, "Processor", the clock, the trademark marks."""
    n = re.sub(r"\((?:R|TM|tm|r)\)", "", name)
    n = re.sub(r"\s+@\s*[\d.]+\s*[GM]Hz\b", "", n)
    n = re.sub(r"\s+(?:\d+|Dual|Quad|Six|Eight|Twelve|Sixteen)-Core(?:\s+Processor)?\s*$", "", n, flags=re.I)
    n = re.sub(r"\s+(?:CPU|Processor)\s*$", "", n, flags=re.I)
    return " ".join(n.split())


def cpu_model(cpuinfo: str = "/proc/cpuinfo") -> str | None:
    """The host's CPU, as /proc/cpuinfo names it (`model name`; an ARM's
    `Hardware`/`Model`), read once; None where it names none. The paging
    bar's tag, "Paging RAM [<CPU model>]" (operator, 2026-12-01)."""
    if cpuinfo not in _cpu_model:
        name = None
        try:
            with open(cpuinfo, encoding="utf-8", errors="replace") as f:
                for line in f:
                    key, _, value = line.partition(":")
                    if key.strip() in ("model name", "Hardware", "Model") and value.strip():
                        name = short_cpu(value)
                        break
        except OSError:
            name = None
        _cpu_model[cpuinfo] = name
    return _cpu_model[cpuinfo]


def paging(device: GpuDevice, host: dict[str, int] | None, floor: int | None = None) -> dict | None:
    """THE SECOND BAR (operator, 2026-12-01: "below the bar with the actual
    memory of the GPU, I want a second bar showing the paging in the system
    RAM"): the card's buffers in system RAM against the host's RAM, in per
    cent of it — `paged`, `other` (the rest of the RAM in use) — with the
    bytes and the keeper's floor. None for a card whose memory IS the
    system's (an integrated one) or where the host's RAM is not read."""
    if device.integrated or not host or not host.get("total"):
        return None
    total, available = host["total"], max(0, host.get("available") or 0)
    paged = min(device.paged, total)
    in_use = max(0, total - available)
    return {"paged": paged, "total": total, "available": available, "floor": floor,
            "other": max(0, in_use - paged), "cpu": cpu_model(),
            # THE LINE'S SCALE (operator, 2026-12-03: "Use total RAM - floor:
            # RAM 0.94/49.89 GiB"): the host's RAM less the keeper's floor —
            # what paging may ever take. For the line only: the keeper's floor
            # rule is unchanged
            "scale": max(0, total - (floor or 0)),
            "paged_pct": 100.0 * paged / total,
            "other_pct": 100.0 * max(0, in_use - paged) / total}


def panel(url: str) -> dict:
    """The fragment's context: unset, unreachable (with why), or the cards."""
    if not url:
        return {"state": "unset", "url": url}
    try:
        snapshot = from_json(_get_json(url.rstrip("/") + "/gpu"))
    except Exception as e:   # noqa: BLE001 — any failure is the panel's
        return {"state": "unreachable", "url": url,   # state, never the page's
                "error": f"{type(e).__name__}: {e}"}
    return {"state": "ok", "url": url, "devices": snapshot.devices, "notes": snapshot.notes}


def governor_shown(devices) -> dict | None:
    """The System tab's governor block, or None where the host has no clock a
    governor could hold: every card read through amdsmi is a WSL2 host's
    (app/engines/gpu_amdsmi.py), whose clock Windows and its driver own — "not
    running" there would report a fault where nothing can run."""
    state = governor()
    if state["state"] == "absent" and devices and all(d.driver == "amdsmi" for d in devices):
        return None
    return state


def governor() -> dict:
    """What the GPU governor last said (app/engines/gpu_governor.py), for the
    System tab: `running` (with whether the clock is pinned now), `error`
    (it runs and cannot set the clock), or `absent` (no heartbeat within
    GOVERNOR_STALE_S). Absent is allowed — chat is slower on an idle card,
    and the tab says so — so this never raises."""
    from ..store import config, db, node_state
    try:
        if not node_state.path().is_file():
            return {"state": "absent"}
        with closing(node_state.connect()) as con:
            payload, age = db._read_sample(con, "gpu_governor", config.GOVERNOR_STALE_S)
    except Exception:   # noqa: BLE001 — a bad reading must not break the page
        return {"state": "absent"}
    if payload is None or payload.get("stopped"):
        return {"state": "absent"}
    if payload.get("error"):
        return {"state": "error", "error": payload["error"]}
    # `level`: the profile's GPU level as applied (app/engines/gpu_level.py `status`)
    return {"state": "running", "pinned": bool(payload.get("pinned")),
            "rest_mhz": payload.get("rest_mhz"), "max_mhz": payload.get("max_mhz"),
            "hold_mhz": payload.get("hold_mhz"), "level": payload.get("level")}

