"""Reads the node's GPUs: each card's memory, and every process's share of it.

Runs as its own service (`python -m app.gpu_probe`, the `gpu-probe` service
of deploy/truenas-app.yaml) and answers GET /gpu with app/engines/gpu.py's
snapshot. It is the one Louise process that may see the host's processes:
a per-process figure needs the host's PID namespace, and a container that
has it can read every other container's files and environment through
/proc. So it gets that and nothing else — no data, no config, no secrets,
no LAN port — and the web, which faces the LAN, asks it over HTTP and never
imports this module (tests/test_gpu_panel.py).

Where each figure comes from (measured on the node, 2026-09-18: kernel
6.18, xe, Arc Pro B70):
- a card's memory: the driver's own query (DRM_IOCTL_XE_DEVICE_QUERY, the
  stable uAPI; its `used` is reported only to CAP_PERFMON), amdgpu's sysfs
  files. No other driver is read;
- a process's memory: the kernel's DRM fdinfo (`drm-resident-vram0` …), one
  record per DRM client, summed per process. The eight model servers
  summed to the driver's count less 25 MB of 25.7 GB;
- what a process serves: its command line — llama-server's `-m`, a Python
  server's directory, Ollama's blob named through its manifest;
- a card's name: pci.ids, pinned in the image (Dockerfile). The node's own
  copy calls the Arc Pro B70 "Battlemage G21 [Intel Graphics]".

It also keeps the card's BUSY TIME, one sample a second for the last hour
(app/engines/gpu_busy.py, from the same fdinfo's engine counters), and answers
GET /busy?since=<unix seconds> with the samples after that instant — the
time series the worker records (docs/notes/gpu-saturation-plan.md, I1).
"""
from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import re
import signal
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlsplit

import threading
import time
from dataclasses import dataclass

from . import gpu_busy, gpu_memory
from .gpu import GpuDevice, GpuProcess, GpuSnapshot, energy_uj, gt_clock, hwmon_dir, read_sensors, size, to_json

PROC = Path("/proc")
SYS_DRM = Path("/sys/class/drm")
DEV_DRI = Path("/dev/dri")
#: the image's pinned copy first (Dockerfile), then the distribution's
PCI_IDS_PATHS = (Path("/usr/share/louise/pci.ids"), Path("/usr/share/misc/pci.ids"),
                 Path("/usr/share/hwdata/pci.ids"))

# The driver's memory query — its ioctl, its structures, the capability it
# wants — lives in app/engines/gpu_memory.py: ONE copy of a kernel ABI. The names below stay because the tests and the notes use them.
DRM_IOCTL_XE_DEVICE_QUERY = gpu_memory.DRM_IOCTL_XE_DEVICE_QUERY
XE_QUERY_MEM_REGIONS = gpu_memory.XE_QUERY_MEM_REGIONS
_XE_QUERY, _XE_REGIONS, _XE_REGION = (gpu_memory._XE_QUERY, gpu_memory._XE_REGIONS,
                                      gpu_memory._XE_REGION)
_ioctl = fcntl.ioctl                          # tests replace it

CAP_SYS_ADMIN, CAP_PERFMON = gpu_memory.CAP_SYS_ADMIN, gpu_memory.CAP_PERFMON

_CARD = re.compile(r"card\d+$")
_MEM = re.compile(r"drm-(total|memory|resident)-([a-z0-9]+):\s*(\d+)(?:\s*([KMG])iB)?\s*$")
_UNIT = {None: 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30}
# a container's id as a cgroup path segment: /docker/<id> on the host, but
# /../<id> seen from the probe's own cgroup namespace (the node, 2026-09-18),
# /system.slice/docker-<id>.scope under systemd's driver
_CGROUP = re.compile(r"[/-]([0-9a-f]{64})(?:\.scope)?(?=/|$)", re.M)
_PYTHON = re.compile(r"python[\d.]*$")
#: a script named like this says nothing; its directory names the server
_GENERIC_SCRIPTS = {"server", "main", "app", "serve", "run", "__main__"}
_MODEL_SUFFIXES = {".gguf", ".bin", ".safetensors", ".onnx", ".xml", ".pt"}
#: THE DYNAMIC LOADER RUN AS THE PROGRAM: LocalAI starts a backend through the
#: loader the backend ships, `…/lib/ld.so …/llama-cpp-fallback --addr …`, so
#: argv[0] is the loader and the panel said "pushed off the card: ld.so"
#: (the operator, 2026-11-23). The program is the loader's first operand
#: (ld.so(8)); these of its options take a value.
_LOADER = re.compile(r"ld(-linux[\w.-]*|-musl[\w.-]*)?\.so(\.\d+)*")
_LOADER_VALUED = {"--library-path", "--preload", "--argv0", "--audit", "--inhibit-rpath",
                  "--glibc-hwcaps-prepend", "--glibc-hwcaps-mask"}


def _read(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return None


# --------------------------------------------------------------------------
# the cards

def cards() -> list[Path]:
    """/sys/class/drm/cardN — the cards, not their connectors (card0-DP-1)."""
    try:
        return sorted((p for p in SYS_DRM.iterdir() if _CARD.fullmatch(p.name)),
                      key=lambda p: int(p.name[4:]))
    except OSError:
        return []


def pci_name(vendor_id: str, device_id: str) -> tuple[str | None, str | None]:
    """(vendor, device) from the first pci.ids found; a device line only
    counts inside its own vendor's block."""
    for path in PCI_IDS_PATHS:
        try:
            lines = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with lines:
            vendor = None
            for line in lines:
                if vendor is None:
                    if line[:4].lower() == vendor_id and line[4:6] == "  ":
                        vendor = line[6:].strip()
                    continue
                if not line.startswith("\t"):
                    if line.strip() and not line.startswith("#"):
                        break                       # the next vendor's block
                    continue
                if not line.startswith("\t\t") and line[1:5].lower() == device_id:
                    return vendor, line[7:].strip()
            if vendor is not None:
                return vendor, None
    return None, None


def perfmon_capable(status: str | None = None) -> bool:
    """Whether the driver will tell us what is used: CAP_PERFMON or
    CAP_SYS_ADMIN in this process's effective set."""
    status = status if status is not None else (_read(PROC / "self" / "status") or "")
    return gpu_memory.perfmon_capable(status)


def _xe_query(fd: int, query: int) -> bytes:
    """The two-call protocol: the kernel says the size, then fills it."""
    return gpu_memory.xe_query(fd, query, ioctl=_ioctl)


def xe_vram(render: Path) -> tuple[int, int]:
    """(total, used) over the card's VRAM regions — one per tile."""
    fd = os.open(render, os.O_RDWR | os.O_CLOEXEC)
    try:
        raw = _xe_query(fd, XE_QUERY_MEM_REGIONS)
    finally:
        os.close(fd)    # before the process scan: the probe never lists itself
    return gpu_memory.xe_vram_regions(raw)


def _int(path: Path) -> int | None:
    text = _read(path)
    try:
        return int(text.strip()) if text is not None else None
    except ValueError:
        return None


def card_vram(card: Path, driver: str, notes: list[str]) -> tuple[int | None, int | None]:
    """(total, used); used is None where the driver will not say."""
    if driver == "xe":
        renders = sorted((card / "device" / "drm").glob("renderD*"))
        if not renders:
            notes.append(f"{card.name}: no render node")
            return None, None
        try:
            total, used = xe_vram(DEV_DRI / renders[0].name)
        except OSError as e:
            notes.append(f"{card.name}: the driver's memory query failed ({e})")
            return None, None
        if not perfmon_capable():
            notes.append(f"{card.name}: the driver reports used memory only to CAP_PERFMON — "
                         f"used is the processes' sum")
            return total, None
        return total, used
    if driver == "amdgpu":
        return (_int(card / "device" / "mem_info_vram_total"),
                _int(card / "device" / "mem_info_vram_used"))
    return None, None


def card_integrated(card: Path, driver: str, total: int | None, notes: list[str]) -> bool | None:
    """Is the card part of the processor? amdgpu: the driver's FUSION flag
    (gpu_memory.amdgpu_integrated). xe: a card with no VRAM region of its own
    is an integrated one. None where it cannot be told — the page then says
    what it always said."""
    if driver == "xe":
        return None if total is None else total == 0
    if driver == "amdgpu":
        renders = sorted((card / "device" / "drm").glob("renderD*"))
        if not renders:
            return None
        try:
            return gpu_memory.amdgpu_integrated(DEV_DRI / renders[0].name, ioctl=_ioctl)
        except OSError as e:
            notes.append(f"{card.name}: whether the card is integrated could not be asked ({e})")
            return None
    return None


# --------------------------------------------------------------------------
# the processes

def parse_fdinfo(text: str) -> tuple[str, str, dict[str, int]] | None:
    """(pdev, client id, bytes per memory region) of a DRM file, else None.
    A region's resident figure wins over amdgpu's legacy `drm-memory-`,
    which wins over `drm-total-`."""
    pdev = client = None
    found: dict[str, dict[str, int]] = {"total": {}, "memory": {}, "resident": {}}
    for line in text.splitlines():
        if line.startswith("drm-pdev:"):
            pdev = line.split(":", 1)[1].strip()
        elif line.startswith("drm-client-id:"):
            client = line.split(":", 1)[1].strip()
        else:
            m = _MEM.match(line)
            if m:
                kind, region, value, unit = m.groups()
                found[kind][region] = int(value) * _UNIT[unit]
    if pdev is None or client is None:
        return None
    regions: dict[str, int] = {}
    for kind in ("total", "memory", "resident"):
        regions.update(found[kind])
    return pdev, client, regions


def _argv(pid_dir: Path) -> list[str]:
    raw = _read(pid_dir / "cmdline") or ""
    return [a for a in raw.split("\0") if a]


def _flag(args: list[str], names: tuple[str, ...]) -> str | None:
    for i, arg in enumerate(args):
        if arg in names and i + 1 < len(args):
            return args[i + 1]
        for name in names:
            if name.startswith("--") and arg.startswith(name + "="):
                return arg[len(name) + 1:]
    return None


def ollama_name(root: Path, blob: PurePosixPath) -> str | None:
    """The tag whose manifest names this blob as its model: Ollama's runner
    is started on `…/models/blobs/sha256-<hex>` and nothing else says which
    model that is. Read through the process's own root."""
    manifests = root / str(blob.parent.parent).lstrip("/") / "manifests"
    digest = "sha256:" + blob.name[len("sha256-"):]
    for dirpath, _dirs, files in sorted(os.walk(manifests)):
        for fname in sorted(files):
            path = Path(dirpath) / fname
            try:
                layers = json.loads(path.read_text()).get("layers", [])
            except (OSError, ValueError, AttributeError):
                continue
            if any(isinstance(layer, dict) and layer.get("digest") == digest
                   and str(layer.get("mediaType", "")).endswith(".model") for layer in layers):
                parts = list(path.relative_to(manifests).parts)
                if len(parts) < 2:
                    continue
                repo, tag = parts[:-1], parts[-1]
                if repo[0] == "registry.ollama.ai":
                    repo = repo[1:]
                if repo and repo[0] == "library":
                    repo = repo[1:]
                return "/".join(repo) + ":" + tag
    return None


def past_loader(args: list[str]) -> list[str]:
    """The program's own argv when a loader ran it: the loader's options
    (`--library-path X`, `--inhibit-cache`, …) skipped to its first operand."""
    skip = False
    for i, arg in enumerate(args):
        if skip:
            skip = False
        elif arg in _LOADER_VALUED:
            skip = True
        elif not arg.startswith("--"):
            return args[i:]
    return []


def label(argv: list[str], root: Path) -> str:
    """What the process serves, from its command line. A LocalAI backend
    names no model there (it arrives by the LoadModel call): the panel names
    it from LocalAI's own list (app/engines/gpu_models.py `process_name`)."""
    if not argv:
        return "?"
    exe, args = PurePosixPath(argv[0]).name, argv[1:]
    if _LOADER.fullmatch(exe):
        program = past_loader(args)
        return label(program, root) if program else exe
    if _PYTHON.fullmatch(exe):
        # A PYTHON SERVER THAT NAMES ITS WEIGHTS IS LABELLED BY THEM, as
        # llama-server is. The model pool started its torch and OpenVINO servers through
        # one launcher (`python -m servers.launch madlad --weights …`), so
        # after the cut-over the panel showed two rows called
        # "servers.launch" — 6.2 GB and 432 MB of the card, and nothing to say
        # which was the translation model (operator, 2026-09-19). Only the
        # long flag: for python, `-m` is the module.
        weights = _flag(args, ("--weights",))
        if weights:
            path = PurePosixPath(weights)
            return path.stem if path.suffix in _MODEL_SUFFIXES else path.name
        skip = False
        for i, arg in enumerate(args):
            if skip:
                skip = False
                continue
            if arg == "-m" and i + 1 < len(args):
                return args[i + 1]
            if arg == "-c":
                return exe
            if arg in ("-X", "-W"):       # options that take a value
                skip = True
                continue
            if arg.startswith("-"):
                continue
            script = PurePosixPath(arg)
            return (script.parent.name if script.stem in _GENERIC_SCRIPTS and script.parent.name
                    else script.stem)
        return exe
    model = _flag(args, ("-m", "--model"))
    if model is None:
        return exe
    path = PurePosixPath(model)
    if path.name.startswith("sha256-") and path.parent.name == "blobs":
        name = ollama_name(root, path)
        return f"{name} (ollama)" if name else f"{path.name[:19]}… (ollama)"
    return path.stem if path.suffix in _MODEL_SUFFIXES else path.name


def container(pid_dir: Path) -> str:
    """The container's hostname when one was given, else its short id;
    "host" for a process outside any container."""
    m = _CGROUP.search(_read(pid_dir / "cgroup") or "")
    if not m:
        return "host"
    full = m.group(1)
    hostname = (_read(pid_dir / "root" / "etc" / "hostname") or "").strip()
    return hostname if hostname and not full.startswith(hostname) else full[:12]


_RSS = re.compile(r"^(RssAnon|RssFile|RssShmem):\s+(\d+)\s+kB", re.M)


def host_memory(pid_dir: Path) -> tuple[int | None, int | None]:
    """(what the process OWNS, what it has merely MAPPED from files), in bytes
    — the kernel's own split of a resident set (`/proc/<pid>/status`):
    `RssAnon` + `RssShmem` is memory that exists because of this process;
    `RssFile` is page cache seen through its mappings, which the kernel takes
    back whenever it wants the room. (None, None) where the kernel gives no
    split, or the process is gone."""
    found = {k: int(v) * 1024 for k, v in _RSS.findall(_read(pid_dir / "status") or "")}
    if "RssAnon" not in found or "RssFile" not in found:
        return None, None
    return found["RssAnon"] + found.get("RssShmem", 0), found["RssFile"]


_NSPID = re.compile(r"^NSpid:\s+([\d\s]+)$", re.M)


def ns_pid(pid_dir: Path) -> int | None:
    """The pid in the process's own (innermost) PID namespace — `NSpid`'s
    last field: a backend's pid as its container's LocalAI gives it."""
    m = _NSPID.search(_read(pid_dir / "status") or "")
    return int(m.group(1).split()[-1]) if m else None


_PPID = re.compile(r"^PPid:\s+(\d+)$", re.M)
#: how far up a GPU client's parents are followed for the model that started it
ANCESTOR_DEPTH = 6


def ns_ancestors(pid_dir: Path, depth: int = ANCESTOR_DEPTH) -> tuple[int, ...]:
    """The process's parent, grandparent… as ITS OWN namespace numbers them,
    nearest first, up to the namespace's edge. A model behind VeGa is
    started as a wrapper (run.sh, then python vega_wrapper.py) whose CHILD,
    the real backend, holds the card, while LocalAI's `/system` gives the
    wrapper's pid (München, 2026-11-11: every vega- model under "card not
    known", nemotron 4729 in /system and 4732 on the B70). The web places a
    model on the card where any of its descendants holds memory
    (app/engines/gpu_models.py `by_card`). `status` is readable without ptrace."""
    status = _read(pid_dir / "status") or ""
    own = _NSPID.search(status)
    if not own:
        return ()
    width = len(own.group(1).split())
    out: list[int] = []
    for _ in range(depth):
        parent = _PPID.search(status)
        if not parent or int(parent.group(1)) <= 1:
            break
        status = _read(PROC / parent.group(1) / "status") or ""
        ns = _NSPID.search(status)
        if not ns or len(ns.group(1).split()) != width:
            break                     # the container's edge: its parent is the host's
        out.append(int(ns.group(1).split()[-1]))
        if out[-1] <= 1:
            break
    return tuple(out)


def ptrace_capable(status: str | None = None) -> bool:
    """CAP_SYS_PTRACE (19) in this process's effective set: what reading
    another process's open files needs."""
    if status is None:
        status = _read(Path("/proc/self/status")) or ""
    for line in status.splitlines():
        if line.startswith("CapEff:"):
            return bool(int(line.split()[1], 16) & (1 << 19))
    return False


def unread_note(denied: int, devices, capable: bool) -> str | None:
    """What the System page says about clients the probe could not read —
    only when it matters: memory on a card that no model it read holds
    (operator, 2026-11-11: "It's likely listing the processes on CPU, only
    models on IGPU shall be considered, also the interface shall mention
    only 'models' not 'processes'"). A process on the CPU holds nothing on
    a card, so the processes the probe may not read are never counted."""
    if not denied:
        return None
    missing = [(d, d.unattributed) for d in devices
               if d.unattributed >= GpuProcess.PUSHED_OUT_FLOOR]
    if not missing:
        return None
    where = "; ".join(f"{size(b)} on {d.name or d.card}" for d, b in missing)
    why = ("the gpu-probe service needs CAP_SYS_PTRACE (cap_add: SYS_PTRACE, deploy/docker/compose.yaml)"
           if not capable else
           "it belongs to a model this probe may not read (another container's user namespace, "
           "or the host's own)")
    return f"memory held by no model shown: {where} — {why}"


# --------------------------------------------------------------------------
# the walk: which processes hold the card, found once for every reader
#
# FINDING A DRM CLIENT IS A WALK OF /proc — every process's descriptors, a
# readlink each — as nvtop and igt's gputop do it; the kernel's per-client
# figures are the DRM fdinfo keys (Documentation/gpu/drm-usage-stats.rst).
# On the node at rest (2026-12-15) that walk is the whole cost of GET /gpu:
# 1,491 processes, 10,909 descriptors, ~1.05 s, of which the six holding the
# card are milliseconds — against the worker's 1.5 s bound (app/engines/gpu.py
# TIMEOUT_S), which a busy minute passed (the worker hung up 5–12 times a
# minute, 15:48–15:50Z, and its room check read "the card cannot be read").
# So the walk runs once per WALK_S on its own thread (`walker`), and a
# reading — `scan`, the busy sampler's `drm_files` — opens only what the last
# walk could not settle (`to_read`): the holders and those too new to have
# been judged.
#
# A PROCESS THE WALK MAY NOT READ IS NOT OPENED AGAIN BY A READING, only
# counted (`refused_unread`): the reading would be refused the same way, so
# opening it buys nothing. On the node after 3611d21 (2026-12-15, 17:34Z) the
# walk found 629 such of 1,500 against six holders, and re-opening them was
# the whole remaining scan, 391–678 ms. They are counted refused as before (the
# panel's "not read" note, the busy sampler's `unreadable`), and one that
# becomes readable and holds the card is read from the next walk on — the
# bound below, as for a process that opens the card late.
#
# THE BOUND: a process the walk saw holding no /dev/dri that opens one later
# (an old process, or a pid reused between walks) is read from the next walk
# on, within WALK_S — the busy sampler's own lag before this (RESCAN_S). A
# NEW process is read by every reading for its first YOUNG_WALKS walks: a
# model server opens the card a few seconds after it starts, when LocalAI
# asks it to load, and the walk may have listed it in between.
# The alternative that would retire the walk: the kernel's debugfs client
# list, /sys/kernel/debug/dri/<minor>/clients (pid per client) — it needs
# debugfs mounted into the probe and root, which the probe has neither of.

WALK_S = gpu_busy.RESCAN_S
#: walks a new process stays read by every reading (×WALK_S: one minute)
YOUNG_WALKS = 6
#: a walk older than this is not trusted (its thread died or stalls): every
#: reading walks in full again, as before the walk existed
STALE_S = 3 * WALK_S


@dataclass(frozen=True)
class Walked:
    """What one walk of /proc found."""
    at: float                    # time.monotonic() when the walk began
    dri: frozenset[int]          # holding a /dev/dri descriptor
    listed: dict[int, int]       # every pid listed -> the walks it has been listed in
    refused: frozenset[int] = frozenset()   # refusing to show their descriptors


_walked: Walked | None = None


def walk() -> Walked:
    """Walk every process once: which hold a /dev/dri descriptor, which
    refuse to be read (counted refused by every reading, opened by none:
    `refused_unread`), and how many walks each pid has been listed in. The
    answer is kept for `to_read` and returned."""
    global _walked
    prior, began = _walked, time.monotonic()
    try:
        names = [e.name for e in os.scandir(PROC) if e.name.isdigit()]
    except OSError:
        names = []
    dri: set[int] = set()
    refused: set[int] = set()
    listed: dict[int, int] = {}
    for name in names:
        pid = int(name)
        # the first walk is the baseline: nothing in it is new
        listed[pid] = (prior.listed.get(pid, 0) + 1) if prior is not None else YOUNG_WALKS + 1
        fd_dir = PROC / name / "fd"
        try:
            fds = os.listdir(fd_dir)
        except PermissionError:
            refused.add(pid)
            continue
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(fd_dir / fd).startswith("/dev/dri/"):
                    dri.add(pid)
                    break
            except PermissionError:
                refused.add(pid)
                break
            except OSError:
                continue
    _walked = Walked(at=began, dri=frozenset(dri), listed=listed, refused=frozenset(refused))
    return _walked


def to_read(names: list[str]) -> list[str]:
    """Of these /proc entries, the ones a reading must open: all of them
    before the first walk or after a stale one; else the holders the last
    walk found, and every pid it listed in fewer than YOUNG_WALKS walks or
    not at all. The refusers it found are not opened (`refused_unread`)."""
    w = _walked
    if w is None or time.monotonic() - w.at > STALE_S:
        return names
    return [n for n in names if int(n) in w.dri or w.listed.get(int(n), 0) <= YOUNG_WALKS]


def refused_unread(names: list[str], read: list[str]) -> list[int]:
    """Of these /proc entries, the pids the last walk was refused and a
    reading did not open (`read`, what `to_read` gave it): counted refused
    by the reading as if it had been refused itself. None before the first
    walk or after a stale one, when the reading opens every process."""
    w = _walked
    if w is None or time.monotonic() - w.at > STALE_S:
        return []
    opened = set(read)
    return [int(n) for n in names if int(n) in w.refused and n not in opened]


def walker(stop: threading.Event, every_s: float = WALK_S) -> None:
    """Walk every `every_s` until `stop`, on a fixed beat. A walk that
    fails is said and the next one tried; past STALE_S the readings walk
    in full themselves."""
    while True:
        began = time.monotonic()
        try:
            walk()
        except Exception as e:   # noqa: BLE001 — said; the readings fall back to their own walk
            print(f"gpu-probe: walk failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        if stop.wait(max(0.0, every_s - (time.monotonic() - began))):
            return


def scan(denied: list[int] | None = None) -> dict[str, list[GpuProcess]]:
    """Every process holding GPU memory, per card (pdev), largest first.

    Reads only the fdinfo of descriptors that point into /dev/dri; a
    process the probe may not read is left out, and its memory shows as
    the driver's unattributed remainder. A client's figures are counted
    once however many descriptors share it (dup, fork).

    NOT READ IS SAID (the node, 2026-11-11: every process list empty on both
    cards, so every model was shown on the largest one). Another process's
    open files and their fdinfo are readable only with ptrace's read access
    (PTRACE_MODE_READ): a probe without CAP_SYS_PTRACE is refused for every
    process that holds a capability it lacks — LocalAI's backends among
    them. Each pid refused is appended to `denied` when given.

    Opens only the processes `to_read` names (the walk, above); the ones the
    walk was refused are not opened and are appended to `denied` all the
    same (`refused_unread`), so it counts them all as before."""
    clients: dict[tuple[str, int], dict[str, dict[str, int]]] = {}
    try:
        names = [e.name for e in os.scandir(PROC) if e.name.isdigit()]
    except OSError:
        return {}
    entries = to_read(names)
    if denied is not None:
        denied.extend(refused_unread(names, entries))
    for name in entries:
        pid_dir = PROC / name
        try:
            fds = os.listdir(pid_dir / "fd")
        except PermissionError:
            if denied is not None:
                denied.append(int(name))
            continue
        except OSError:
            continue
        refused = False
        for fd in fds:
            try:
                if not os.readlink(pid_dir / "fd" / fd).startswith("/dev/dri/"):
                    continue
            except PermissionError:
                refused = True
                continue
            except OSError:
                continue
            try:
                text = (pid_dir / "fdinfo" / fd).read_text(encoding="utf-8", errors="replace")
            except PermissionError:
                refused = True
                continue
            except OSError:
                text = None
            parsed = parse_fdinfo(text) if text else None
            if parsed is not None:
                pdev, client, regions = parsed
                clients.setdefault((pdev, int(name)), {})[client] = regions
        if refused and denied is not None:
            denied.append(int(name))
    out: dict[str, list[GpuProcess]] = {}
    for (pdev, pid), per_client in clients.items():
        vram = sum(v for r in per_client.values() for k, v in r.items() if k.startswith("vram"))
        host = sum(v for r in per_client.values() for k, v in r.items() if not k.startswith("vram"))
        if vram == 0 and host == 0:
            continue          # a client that holds nothing (an enumeration, a probe)
        pid_dir = PROC / str(pid)
        argv = _argv(pid_dir)
        ram, mapped = host_memory(pid_dir)
        out.setdefault(pdev, []).append(GpuProcess(
            pid=pid, label=label(argv, pid_dir / "root"),
            command=_command(argv),
            container=container(pid_dir), vram=vram, host=host, ram=ram, mapped=mapped,
            ns_pid=ns_pid(pid_dir), ns_ancestors=ns_ancestors(pid_dir)))
    for procs in out.values():
        procs.sort(key=lambda p: (-p.vram, -p.host, p.pid))
    return out


def _command(argv: list[str]) -> str:
    """The program's name, the loader's own operand where a loader ran it."""
    if not argv:
        return "?"
    exe = PurePosixPath(argv[0]).name
    if _LOADER.fullmatch(exe):
        program = past_loader(argv[1:])
        return PurePosixPath(program[0]).name if program else exe
    return exe


def holder(pid_dir: Path) -> gpu_busy.Holder | None:
    """Who a process is, as the panel names it — for the busy samples."""
    try:
        pid = int(pid_dir.name)
    except ValueError:
        return None
    return gpu_busy.Holder(pid=pid, label=label(_argv(pid_dir), pid_dir / "root"),
                           container=container(pid_dir))


def card_pdevs() -> list[str]:
    """Every card's PCI address, so a card nobody uses still has samples
    (busy 0) rather than none."""
    out = []
    for card in cards():
        try:
            out.append((card / "device").resolve().name)
        except OSError:
            continue
    return out


def card_drivers() -> list[tuple[str, str, Path]]:
    """(pdev, driver, sysfs device dir) of every card: what the driver-level
    busy sources are found from (app/engines/gpu_pmu.py)."""
    out = []
    for card in cards():
        dev = card / "device"
        try:
            out.append((dev.resolve().name, Path(os.readlink(dev / "driver")).name, dev))
        except OSError:
            continue
    return out


def busy_sampler() -> gpu_busy.BusySampler:
    """The probe's sampler over the host's /proc (PROC at call time, so the
    tests' fake one is used): each card's figure from its driver (xe's perf
    PMU under the probe's CAP_PERFMON, amdgpu's sysfs), fdinfo for who. A
    WSL2 host has no DRM card: amdsmi's (app/engines/gpu_amdsmi.py) instead."""
    from . import gpu_amdsmi
    from . import gpu_pmu

    def devices():
        if not cards() and gpu_amdsmi.enabled():
            return gpu_amdsmi.sources()
        return gpu_pmu.sources(card_drivers())
    return gpu_busy.BusySampler(lambda: gpu_busy.drm_files(
        PROC, holder, select=to_read, refused=lambda names, read: len(refused_unread(names, read))), card_pdevs,
                                devices=devices)


# --------------------------------------------------------------------------
# the snapshot, and the service

# The card's power is the change of its energy counter over time. The panel
# asks every 5 s, so the previous request's reading is the interval; with
# none recent enough, two readings POWER_WINDOW_S apart.
POWER_WINDOW_S = 0.25
_POWER_MAX_AGE_S = 60.0
_last_energy: dict[str, tuple[float, int]] = {}
_energy_lock = threading.Lock()


def card_power(pdev: str, hwmon) -> float | None:
    now, energy = time.monotonic(), energy_uj(hwmon)
    if energy is None:
        return None
    with _energy_lock:
        prev = _last_energy.get(pdev)
        _last_energy[pdev] = (now, energy)
    if prev is None or now - prev[0] > _POWER_MAX_AGE_S or energy < prev[1]:
        time.sleep(POWER_WINDOW_S)
        prev, now, energy = (now, energy), time.monotonic(), energy_uj(hwmon)
        if energy is None:
            return None
        with _energy_lock:
            _last_energy[pdev] = (now, energy)
    elapsed = now - prev[0]
    return None if elapsed <= 0 else (energy - prev[1]) / elapsed / 1e6


def amdsmi_snapshot() -> GpuSnapshot | None:
    """A WSL2 host's cards (no DRM, app/engines/gpu_amdsmi.py): memory and name, no
    processes — under WSL amdsmi names none. None where it is not one."""
    from . import gpu_amdsmi
    if cards() or not gpu_amdsmi.enabled():
        return None
    devices = []
    for i, c in enumerate(gpu_amdsmi.cards()):
        vendor, name = pci_name(c.vendor_id, c.device_id)
        devices.append(GpuDevice(card=f"dxg{i}", pdev=c.pdev, driver="amdsmi",
                                 vendor_id=c.vendor_id, device_id=c.device_id,
                                 vendor=vendor, name=c.name or name,
                                 vram_total=c.vram_total, vram_used=c.vram_used,
                                 integrated=None))
    return GpuSnapshot(devices=tuple(devices), notes=(
        "WSL2: read through amdsmi — the card's memory and busy share, not who "
        "holds it; the busy share includes the host's desktop on that card",))


def snapshot() -> GpuSnapshot:
    wsl = amdsmi_snapshot()
    if wsl is not None:
        return wsl
    notes: list[str] = []
    found = []
    for card in cards():
        dev = card / "device"
        try:
            driver = Path(os.readlink(dev / "driver")).name
        except OSError:
            continue
        vendor_id = (_read(dev / "vendor") or "").strip().lower().removeprefix("0x")
        device_id = (_read(dev / "device") or "").strip().lower().removeprefix("0x")
        vendor, name = pci_name(vendor_id, device_id)
        total, used = card_vram(card, driver, notes)
        integrated = card_integrated(card, driver, total, notes)
        pdev = dev.resolve().name
        hwmon = hwmon_dir(dev)
        sensors = read_sensors(hwmon, power_w=card_power(pdev, hwmon), clock=gt_clock(dev))
        found.append((card.name, pdev, driver, vendor_id, device_id,
                      vendor, name, total, used, sensors, integrated))
    denied: list[int] = []
    per_card = scan(denied)     # after every query has closed its descriptor
    devices = tuple(GpuDevice(card=c, pdev=pdev, driver=drv, vendor_id=vid, device_id=did,
                              vendor=ven, name=nm, vram_total=tot, vram_used=use,
                              processes=tuple(per_card.get(pdev, ())), sensors=sen,
                              integrated=igp)
                    for c, pdev, drv, vid, did, ven, nm, tot, use, sen, igp in found)
    note = unread_note(len(denied), devices, ptrace_capable())
    if note:
        notes.append(note)
    return GpuSnapshot(devices=devices, notes=tuple(notes))


#: the running sampler; None until main() starts it (or in --once)
SAMPLER: gpu_busy.BusySampler | None = None


def busy_answer(query: str) -> tuple[int, dict]:
    """GET /busy's status and body: the samples after `since` (all kept
    when absent); 503 while no sampler runs; 400 for a `since` that is no
    number."""
    if SAMPLER is None:
        return 503, {"error": "the busy sampler is not running"}
    raw = parse_qs(query).get("since", [None])[0]
    try:
        since = float(raw) if raw not in (None, "") else None
    except ValueError:
        since = math.nan
    if since is not None and not math.isfinite(since):
        return 400, {"error": "since must be Unix seconds"}
    return 200, SAMPLER.since(since)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:   # noqa: N802 — http.server's name
        url = urlsplit(self.path)
        if self.path == "/health":
            self._send(200, b"ok", "text/plain")
        elif url.path == "/busy":
            status, answer = busy_answer(url.query)
            self._send(status, json.dumps(answer).encode(), "application/json")
        elif self.path == "/gpu":
            try:
                body, status = json.dumps(to_json(snapshot())).encode(), 200
            except Exception as e:   # noqa: BLE001 — said to the web, which shows it
                body, status = json.dumps({"error": f"{type(e).__name__}: {e}"}).encode(), 500
            self._send(status, body, "application/json")
        else:
            self._send(404, b"not found", "text/plain")

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:   # noqa: A002
        pass     # the panel polls every 5 s; a line per poll says nothing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.gpu_probe", description=__doc__.split("\n")[0])
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--once", action="store_true", help="print one snapshot as JSON and exit")
    ns = parser.parse_args(argv)
    if ns.once:
        print(json.dumps(to_json(snapshot()), indent=2))
        return 0
    # a reader: nothing to finish on a stop but the reply in flight; the
    # busy samples are memory only, and the counters they come from are the
    # kernel's, cumulative, so a restart loses an hour of history and nothing
    # else
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    global SAMPLER
    SAMPLER = busy_sampler()
    # the walker's first walk starts at once; a reading before it ends walks
    # in full itself (`to_read`), as before the walk existed
    threading.Thread(target=walker, args=(threading.Event(),), name="proc-walk", daemon=True).start()
    threading.Thread(target=SAMPLER.run, args=(threading.Event(),),
                     name="busy-sampler", daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", ns.port), _Handler)
    print(f"gpu-probe: serving /gpu and /busy on :{server.server_address[1]}",
          file=sys.stderr, flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
