"""A card's busy share as its DRIVER counts it, for the whole card at once.

The probe's per-client counters (app/engines/gpu_busy.py, DRM fdinfo) need ptrace
read access to every process holding the card, which a container gets only
with CAP_SYS_PTRACE — with the host's PID namespace, the power to read and
write every process's memory, the worker's node key among them (invariant
8). On the node the probe had CAP_PERFMON alone and read 0 % of a card
gpu_busy.py read at 34–37 % (München, 2026-11-01): every model server's
fdinfo was "Permission denied". So the CARD's figure comes from the driver:

- xe: its perf PMU (Documentation/gpu/xe/xe_pmu.rst, kernel 6.15+), events
  `engine-active-ticks` and `engine-total-ticks` per engine instance —
  what igt's intel_gpu_top reads. A system-wide PMU: perf_event_open with
  pid -1 on a CPU of its `cpumask`, allowed by CAP_PERFMON, which the probe
  already holds. The PMU's own `format/` and `events/` say how an event's
  config is built; nothing here hard-codes a bit position.
- amdgpu: `device/gpu_busy_percent` in sysfs, the firmware's own average,
  readable by anyone.

Per-process attribution stays fdinfo's, where it can be read.

THE COUNTERS ARE OPEN ONLY WHILE THE CARD WORKS (München, 2026-12-01: the
B70 at 2800 MHz and 92 W with no model loaded, its GT in C0, ~110 s of RC6
in 10 h). xe takes GT forcewake when an engine or frequency event is
created and holds it until the event is closed (xe_pmu.c,
`event_gt_forcewake`, 6.15 to today's master): a GT held in forcewake
never enters C6, and the probe held its engine events open for ever. So
`XePmu` closes them once every engine read idle for IDLE_CLOSE_S, and then
watches each GT's `gt-c6-residency` event — no forcewake at its creation —
reopening the engine counters the second a GT seen asleep spends more than
WAKE_SHARE of an interval out of C6 (`_sample_asleep`). While closed, a
second a GT spent in C6 is a second none of its engines ran: their share is
0, said as such (`state` "c6"); the second after the close and the second a
GT woke have no figure (baselines).

THE STANDARD ALTERNATIVE, written down: read GuC's engine activity without
holding forcewake (the PMU would have to take it at each read instead, which
perf's read path cannot sleep for) — a kernel change, xe's to make.
"""
from __future__ import annotations

import ctypes
import os
import platform
import re
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

SYS = Path("/sys")
#: xe's engine classes (uapi DRM_XE_ENGINE_CLASS_*), named as fdinfo names them
XE_CLASSES = {0: "rcs", 1: "bcs", 2: "vcs", 3: "vecs", 4: "ccs"}
#: the classes that compute: the card's figure is theirs (app/engines/gpu_busy.py
#: COMPUTE_ENGINES), so the GTs carrying them decide whether a second has one
XE_COMPUTE = frozenset({"rcs", "ccs"})
XE_MAX_GT = 4
XE_MAX_INSTANCE = 16
#: rounding the driver's two counters can produce; above it a share is dropped
SLACK = 0.02
#: every engine idle this long: the engine counters close and the GT may sleep
IDLE_CLOSE_S = 30.0
#: an engine share at or under this is idle (GuC's own housekeeping)
IDLE_SHARE = 0.001
#: a GT out of C6 for more than this share of an interval has work: the
#: engine counters reopen (a reader's forcewake — an fdinfo read, a cur_freq
#: read — wakes it for microseconds, far under it)
WAKE_SHARE = 0.2
#: no GT seen in C6 this long after the counters closed: they reopen
NEVER_SLEPT_S = 5.0

_TERM = re.compile(r"^config:(\d+)(?:-(\d+))?$")
PERF_FLAG_FD_CLOEXEC = 8
#: sizeof(struct perf_event_attr), PERF_ATTR_SIZE_VER8
PERF_ATTR_SIZE = 136
_SYSCALL = {"x86_64": 298, "aarch64": 241}


class Source(Protocol):
    kind: str

    def sample(self) -> dict[str, float] | None:
        """Each engine class's busy share since the last call; None when
        there is none yet (a baseline) or the driver could not be read."""


# ---------------------------------------------------------------- perf

def perf_open(pmu_type: int, config: int, cpu: int) -> int:
    """perf_event_open(2) for a system-wide counter: the fd, or OSError."""
    nr = _SYSCALL.get(platform.machine())
    if nr is None:
        raise OSError(f"perf_event_open: no syscall number for {platform.machine()}")
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    attr = ctypes.create_string_buffer(
        struct.pack("<IIQ", pmu_type, PERF_ATTR_SIZE, config) + bytes(PERF_ATTR_SIZE - 16),
        PERF_ATTR_SIZE)
    fd = libc.syscall(ctypes.c_long(nr), attr, ctypes.c_int(-1), ctypes.c_int(cpu),
                      ctypes.c_int(-1), ctypes.c_ulong(PERF_FLAG_FD_CLOEXEC))
    if fd < 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err))
    return int(fd)


def perf_read(fd: int) -> int:
    return struct.unpack("<Q", os.read(fd, 8))[0]


def _terms(text: str) -> dict[str, int]:
    """`event=0x02,foo=3,bar` → {"event": 2, "foo": 3, "bar": 1}."""
    out: dict[str, int] = {}
    for term in text.strip().split(","):
        if not term:
            continue
        name, sep, value = term.partition("=")
        out[name.strip()] = int(value, 0) if sep else 1
    return out


@dataclass
class XePmu:
    """The xe PMU of one card: busy share per engine class, summed over its
    instances and divided by their count (a class tops at 1.0)."""
    pmu_dir: Path
    open_event: Callable[[int, int, int], int] = perf_open
    read_event: Callable[[int], int] = perf_read
    close_event: Callable[[int], None] = os.close
    kind: str = "pmu"
    mono_ns: Callable[[], int] = time.monotonic_ns
    _pairs: list[tuple[str, int, int]] = field(default_factory=list)   # class, active fd, total fd
    _last: dict[str, tuple[int, int]] | None = None
    error: str | None = None
    #: what `open` found: (class, active config, total config), reopened from
    _configs: list[tuple[int, str, int, int]] = field(default_factory=list)   # gt, class, active, total
    #: the GTs with an engine counter
    _gts: set[int] = field(default_factory=set)
    #: each GT's gt-c6-residency event: (gt, fd)
    _c6: list[tuple[int, int]] = field(default_factory=list)
    _c6_last: dict[int, int] | None = None
    _c6_ns: int | None = None
    #: since the counters closed: when, and the GTs seen asleep (a GT can wake only once it slept)
    _closed_ns: int | None = None
    _slept: set[int] = field(default_factory=set)
    _idle_since_ns: int | None = None
    #: "engines" while the engine counters are open, "c6" while the GT is watched asleep
    state: str = "engines"

    def __post_init__(self) -> None:
        self.pmu_type = int((self.pmu_dir / "type").read_text().strip())
        cpus = (self.pmu_dir / "cpumask").read_text().strip() if (self.pmu_dir / "cpumask").exists() else "0"
        self.cpu = int(re.split(r"[,-]", cpus)[0] or 0)
        self.formats: dict[str, tuple[int, int]] = {}
        for f in (self.pmu_dir / "format").iterdir():
            m = _TERM.match(f.read_text().strip())
            if m is None:
                raise ValueError(f"{f.name}: a format this reader does not build ({f.read_text().strip()!r})")
            lo = int(m.group(1))
            self.formats[f.name] = (lo, int(m.group(2) or lo))
        self.events = {name: _terms((self.pmu_dir / "events" / name).read_text())
                       for name in ("engine-active-ticks", "engine-total-ticks")}
        c6 = self.pmu_dir / "events" / "gt-c6-residency"
        self.c6_event = _terms(c6.read_text()) if c6.exists() else None

    def config(self, terms: dict[str, int]) -> int:
        out = 0
        for name, value in terms.items():
            lo, hi = self.formats[name]
            width = hi - lo + 1
            if value >> width:
                raise ValueError(f"{name}={value} does not fit {width} bits")
            out |= value << lo
        return out

    def open(self) -> int:
        """Open both counters of every engine instance the driver accepts;
        an instance it refuses ends that class on that GT. Returns how many."""
        for gt in range(XE_MAX_GT):
            for cls, name in XE_CLASSES.items():
                for inst in range(XE_MAX_INSTANCE):
                    where = {"gt": gt, "engine_class": cls, "engine_instance": inst}
                    if not set(where) <= set(self.formats):
                        raise ValueError("the PMU's format names no gt/engine_class/engine_instance")
                    try:
                        active = self.open_event(self.pmu_type, self.config(
                            {**self.events["engine-active-ticks"], **where}), self.cpu)
                    except OSError:
                        break
                    try:
                        total = self.open_event(self.pmu_type, self.config(
                            {**self.events["engine-total-ticks"], **where}), self.cpu)
                    except OSError:
                        self._close(active)
                        break
                    self._pairs.append((name, active, total))
                    self._gts.add(gt)
                    self._configs.append((gt, name, self.config({**self.events["engine-active-ticks"], **where}),
                                          self.config({**self.events["engine-total-ticks"], **where})))
        if self.c6_event is not None and "gt" in self.formats:
            for gt in sorted(self._gts):
                try:
                    self._c6.append((gt, self.open_event(self.pmu_type, self.config({**self.c6_event, "gt": gt}),
                                                         self.cpu)))
                except OSError:
                    continue                  # no C6 watch on that GT: its counters stay open
        return len(self._pairs)

    def _close(self, fd: int) -> None:
        try:
            self.close_event(fd)
        except OSError:
            pass

    def _close_engines(self) -> None:
        for _, active, total in self._pairs:
            self._close(active)
            self._close(total)
        self._pairs.clear()
        self._last = None

    def _reopen_engines(self) -> bool:
        pairs: list[tuple[str, int, int]] = []
        try:
            for _gt, name, a, t in self._configs:
                active = self.open_event(self.pmu_type, a, self.cpu)
                try:
                    total = self.open_event(self.pmu_type, t, self.cpu)
                except OSError:
                    self._close(active)
                    raise
                pairs.append((name, active, total))
        except OSError as e:
            for _, active, total in pairs:
                self._close(active)
                self._close(total)
            self.error = f"reopening the engine counters: {type(e).__name__}: {e}"
            return False
        self._pairs, self._last = pairs, None
        return True

    def _c6_read(self) -> dict[int, int]:
        return {gt: self.read_event(fd) for gt, fd in self._c6}

    def sample(self) -> dict[str, float] | None:
        """Each class's busy share since the last call (the module's
        docstring: the counters close after an idle spell and reopen when a
        GT wakes)."""
        now_ns = self.mono_ns()
        if self.state == "c6":
            return self._sample_asleep(now_ns)
        got = self._sample_engines()
        if got is None or not self._c6 or not self._configs:
            self._idle_since_ns = None
            return got
        if any(v > IDLE_SHARE for v in got.values()):
            self._idle_since_ns = None
        elif self._idle_since_ns is None:
            self._idle_since_ns = now_ns
        elif now_ns - self._idle_since_ns >= IDLE_CLOSE_S * 1e9:
            self._close_engines()             # the GT's forcewake goes with them
            self.state, self._idle_since_ns = "c6", None
            # the next second is a baseline: the GT takes time to reach C6 once the
            # forcewake is put, and judging that second woke it again (the node,
            # 2026-12-01 09:15Z: RC6 1 %, the counters reopened every ~31 s)
            self._c6_last, self._c6_ns, self._closed_ns, self._slept = None, None, now_ns, set()
        return got

    def _sample_asleep(self, now_ns: int) -> dict[str, float] | None:
        """While the counters are closed. A GT in C6 for at least
        1 - WAKE_SHARE of the interval SLEPT; one seen asleep since the close
        and now out of C6 WOKE, and the counters reopen. A GT never seen asleep
        is no wake signal (a media GT may never show C6), but where a COMPUTE
        GT has not slept NEVER_SLEPT_S after the close, it is awake and
        unmeasured and the counters reopen: the card is never left unmeasured
        while awake. A second has a figure only once every compute GT was seen
        asleep — the media GT asleep says nothing of the card's compute
        (the node, 2026-12-22: gt1 asleep, gt0 at 2800 MHz and 90 W
        embedding, and "busy 0 %": the zeros were vcs/vecs alone)."""
        try:
            now = self._c6_read()
        except OSError as e:
            self.error = f"{type(e).__name__}: {e}"
            now = None
        before, before_ns = self._c6_last, self._c6_ns
        self._c6_last, self._c6_ns = now, now_ns
        if now is None:
            self._wake()
            return None
        if before is None or before_ns is None or now_ns <= before_ns:
            return None                       # the baseline after the close
        span_ms = (now_ns - before_ns) / 1e6
        asleep = {g for g in now if now[g] - before.get(g, now[g]) >= (1.0 - WAKE_SHARE) * span_ms}
        if any(g in self._slept and g not in asleep for g in now):
            self._wake()
            return None
        self._slept |= asleep
        compute = self._compute_gts()
        if not compute <= self._slept:
            if self._closed_ns is not None and now_ns - self._closed_ns >= NEVER_SLEPT_S * 1e9:
                self._wake()
            return None
        return {name: 0.0 for gt, name, _, _ in self._configs if gt in self._slept}

    def _compute_gts(self) -> set[int]:
        """The GTs carrying a compute engine (XE_COMPUTE); every GT with an
        engine counter where none does."""
        found = {gt for gt, name, _, _ in self._configs if name in XE_COMPUTE}
        return found or {gt for gt, _, _, _ in self._configs}

    def _wake(self) -> None:
        """Reopen the engine counters; the second it woke has no figure (a baseline)."""
        if self._reopen_engines():
            self.state = "engines"

    def _sample_engines(self) -> dict[str, float] | None:
        now: dict[str, tuple[int, int]] = {}
        try:
            for name, active, total in self._pairs:
                a, t = now.get(name, (0, 0))
                now[name] = (a + self.read_event(active), t + self.read_event(total))
        except OSError as e:
            self.error = f"{type(e).__name__}: {e}"
            self._last = None
            return None
        before, self._last = self._last, now
        if before is None:
            return None
        out: dict[str, float] = {}
        for name, (a1, t1) in now.items():
            a0, t0 = before.get(name, (a1, t1))
            if t1 <= t0 or a1 < a0:
                continue                      # no time passed, or a reset: no figure
            share = (a1 - a0) / (t1 - t0)
            if share > 1.0 + SLACK:
                continue                      # impossible: dropped, never averaged in
            out[name] = min(share, 1.0)
        return out

    def close(self) -> None:
        self._close_engines()
        for _, fd in self._c6:
            self._close(fd)
        self._c6.clear()


# ---------------------------------------------------------------- amdgpu

@dataclass
class AmdgpuBusy:
    """amdgpu's `gpu_busy_percent`: the firmware's own average, now."""
    path: Path
    kind: str = "sysfs"

    def sample(self) -> dict[str, float] | None:
        try:
            pct = int(self.path.read_text().strip())
        except (OSError, ValueError):
            return None
        return {"gfx": max(0, min(pct, 100)) / 100}


# ---------------------------------------------------------------- finding them

def xe_pmu_dir(pdev: str, sys_root: Path = SYS) -> Path:
    """xe names its PMU `xe_<PCI address>` with ':' as '_' (xe_pmu.c)."""
    return sys_root / "bus" / "event_source" / "devices" / ("xe_" + pdev.replace(":", "_"))


def sources(cards: list[tuple[str, str, Path]], sys_root: Path = SYS,
            open_event: Callable[[int, int, int], int] = perf_open,
            read_event: Callable[[int], int] = perf_read) -> tuple[dict[str, Source], dict[str, str]]:
    """For each card (pdev, driver, its sysfs device dir): its driver-level
    source where one can be opened, and for the others why not."""
    found: dict[str, Source] = {}
    why: dict[str, str] = {}
    for pdev, driver, device in cards:
        if driver == "xe":
            d = xe_pmu_dir(pdev, sys_root)
            if not (d / "events" / "engine-active-ticks").exists():
                why[pdev] = f"no xe PMU engine activity at {d} (kernel 6.15+, GuC support)"
                continue
            try:
                pmu = XePmu(d, open_event=open_event, read_event=read_event)
                if pmu.open() == 0:
                    why[pdev] = "the xe PMU opened no engine counter (CAP_PERFMON?)"
                    continue
            except (OSError, ValueError, KeyError) as e:
                why[pdev] = f"the xe PMU: {type(e).__name__}: {e}"
                continue
            found[pdev] = pmu
        elif driver == "amdgpu":
            p = device / "gpu_busy_percent"
            if p.exists():
                found[pdev] = AmdgpuBusy(p)
            else:
                why[pdev] = f"no {p}"
        else:
            why[pdev] = f"no driver-level busy source for {driver!r}"
    return found, why
