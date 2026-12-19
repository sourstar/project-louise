"""The GPU probe (app/engines/gpu_probe.py) against a fake /proc, /sys and /dev/dri.

The fdinfo texts and command lines are the node's own, read on 2026-09-18
(kernel 6.18, xe, Arc Pro B70); the ioctl is the xe uAPI's, faked at the
syscall.
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from app.engines import gpu
from app.engines import gpu_probe as gp

PDEV = "0000:03:00.0"
QWEN_ID = "87f3fbd3e86a3e7f566abd0c5da0218aff5ddd1382b93c03a" + "0" * 15
MADLAD_ID = "131f8e039aaa05efe404d44f9a8890756c3f22a547c44b3d2" + "0" * 15
OLLAMA_ID = "9f59901546a15ef271946b3ad14c121a0ded185e70d181b08" + "0" * 15
BLOB = "a3de86cd1c132c822487ededd47a324c5049139" + "5" * 25


def xe_fdinfo(client: int, vram_kib: int, gtt_kib: int = 0, system_kib: int = 0,
              pdev: str = PDEV) -> str:
    """The shape xe prints, 2026-09-18."""
    return (f"pos:\t0\nflags:\t02100002\nmnt_id:\t1234\nino:\t567\n"
            f"drm-driver:\txe\ndrm-client-id:\t{client}\ndrm-pdev:\t{pdev}\n"
            f"drm-total-system:\t{system_kib} KiB\ndrm-shared-system:\t0\n"
            f"drm-active-system:\t0\ndrm-resident-system:\t{system_kib} KiB\n"
            f"drm-purgeable-system:\t0\n"
            f"drm-total-gtt:\t{gtt_kib} KiB\ndrm-shared-gtt:\t0\ndrm-active-gtt:\t0\n"
            f"drm-resident-gtt:\t{gtt_kib} KiB\n"
            f"drm-total-vram0:\t{vram_kib} KiB\ndrm-shared-vram0:\t0\n"
            f"drm-active-vram0:\t0\ndrm-resident-vram0:\t{vram_kib} KiB\n"
            f"drm-cycles-rcs:\t0\ndrm-total-cycles-rcs:\t123456\n")


def _process(proc: Path, pid: int, argv: list[str], cgroup: str,
             fds: dict[str, tuple[str, str | None]], hostname: str | None = None) -> Path:
    d = proc / str(pid)
    (d / "fd").mkdir(parents=True)
    (d / "fdinfo").mkdir()
    (d / "cmdline").write_text("\0".join(argv) + "\0")
    (d / "cgroup").write_text(cgroup + "\n")
    for fd, (target, info) in fds.items():
        os.symlink(target, d / "fd" / fd)
        if info is not None:
            (d / "fdinfo" / fd).write_text(info)
    if hostname is not None:
        (d / "root" / "etc").mkdir(parents=True)
        (d / "root" / "etc" / "hostname").write_text(hostname + "\n")
    return d


@pytest.fixture
def proc(tmp_path, monkeypatch) -> Path:
    """Four GPU processes as the node had them, a host one holding nothing,
    and one that is not a GPU client at all."""
    proc = tmp_path / "proc"
    render = "/dev/dri/renderD128"
    _process(proc, 9317,
             ["/app/llama-server", "-m", "/models/Qwen3-Embedding-4B-Q4_K_M.gguf",
              "--embeddings", "--pooling", "last", "-ngl", "999"],
             f"0::/../{QWEN_ID}",           # as the probe's own cgroup namespace sees it
             {"0": ("pipe:[1]", None), "3": (render, xe_fdinfo(7, 9586248, 3974600, 125568)),
              # a dup of fd 3: the same client, counted once
              "4": (render, xe_fdinfo(7, 9586248, 3974600, 125568)),
              "5": (render, xe_fdinfo(52, 144, 4520, 64896)),
              "6": ("/dev/null", "pos:\t0\nflags:\t02\n")},
             hostname=QWEN_ID[:12])
    _process(proc, 978631, ["python3", "/srv/madlad-translate/server.py"],
             f"0::/docker/{MADLAD_ID}",
             {"3": (render, xe_fdinfo(782, 6377712, 79080, 125824)),
              "4": (render, xe_fdinfo(784, 112, 40, 62976))},
             hostname="translate-gpu-madlad")
    ollama = _process(proc, 1034812,
                      ["/usr/lib/ollama/llama-server", "--model",
                       f"/root/.ollama/models/blobs/sha256-{BLOB}", "--port", "40117"],
                      f"0::/system.slice/docker-{OLLAMA_ID}.scope",   # systemd's driver
                      {"3": (render, xe_fdinfo(828, 0)),
                       "4": (render, xe_fdinfo(829, 6329720, 68292))},
                      hostname=OLLAMA_ID[:12])
    manifests = ollama / "root" / "root" / ".ollama" / "models" / "manifests"
    for repo, digest in ((("registry.ollama.ai", "library", "qwen3", "8b"), BLOB),
                         (("registry.ollama.ai", "library", "llama3", "latest"), "f" * 64)):
        path = manifests.joinpath(*repo)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"layers": [
            {"mediaType": "application/vnd.ollama.image.template", "digest": "sha256:" + "e" * 64},
            {"mediaType": "application/vnd.ollama.image.model", "digest": "sha256:" + digest}]}))
    _process(proc, 555, ["/usr/bin/some-monitor"], "0::/system.slice/monitor.service",
             {"3": (render, xe_fdinfo(900, 0))})
    _process(proc, 777, ["/usr/sbin/sshd"], "0::/system.slice/ssh.service",
             {"3": ("socket:[99]", "pos:\t0\n")})
    (proc / "self").mkdir()
    monkeypatch.setattr(gp, "PROC", proc)
    return proc


@pytest.fixture(autouse=True)
def no_walk_yet(monkeypatch):
    """Every test starts before the first walk (`gp._walked` restored after)."""
    monkeypatch.setattr(gp, "_walked", None)


# ---------------------------------------------------------------- fdinfo

def test_fdinfo_prefers_resident_and_reads_every_unit():
    pdev, client, regions = gp.parse_fdinfo(
        "drm-driver:\txe\ndrm-client-id:\t7\ndrm-pdev:\t0000:03:00.0\n"
        "drm-total-vram0:\t2 GiB\ndrm-resident-vram0:\t1 MiB\n"
        "drm-total-gtt:\t3 KiB\ndrm-total-system:\t0\ndrm-total-cycles-rcs:\t99\n")
    assert (pdev, client) == ("0000:03:00.0", "7")
    assert regions == {"vram0": 1 << 20, "gtt": 3 << 10, "system": 0}


def test_fdinfo_reads_amdgpus_legacy_keys():
    _, _, regions = gp.parse_fdinfo(
        "drm-driver:\tamdgpu\ndrm-pdev:\t0000:13:00.0\ndrm-client-id:\t3\n"
        "drm-memory-vram:\t1024 KiB\ndrm-memory-gtt:\t2 MiB\ndrm-memory-cpu:\t0 KiB\n")
    assert regions == {"vram": 1 << 20, "gtt": 2 << 20, "cpu": 0}


def test_a_file_that_is_no_drm_client_is_none():
    assert gp.parse_fdinfo("pos:\t0\nflags:\t02\n") is None
    assert gp.parse_fdinfo("drm-driver:\txe\ndrm-total-vram0:\t1 KiB\n") is None


# ---------------------------------------------------------------- labels

@pytest.mark.parametrize("argv,expected", [
    (["/app/llama-server", "-m", "/models/bge-m3-FP16.gguf", "--embeddings"], "bge-m3-FP16"),
    (["/app/llama-server", "--model=/models/MedCPT-Query-Encoder-f16.gguf"],
     "MedCPT-Query-Encoder-f16"),
    (["python3", "/srv/madlad-translate/server.py"], "madlad-translate"),
    (["python3", "-u", "/srv/dnabert2/embed_server.py"], "embed_server"),
    (["python3.12", "-X", "dev", "-m", "uvicorn", "app:api"], "uvicorn"),
    (["python", "-c", "import x"], "python"),
    (["/usr/bin/some-monitor", "--interval", "5"], "some-monitor"),
    (["/app/server", "--model", "/data/madlad400-3b-mt-bf16"], "madlad400-3b-mt-bf16"),
    ([], "?"),
])
def test_the_label_names_what_the_process_serves(argv, expected, tmp_path):
    assert gp.label(argv, tmp_path) == expected


# LocalAI starts a backend through the loader the backend ships (the node,
# 2026-11-23: "pushed off the card: ld.so")
_B = "/backends/louise-sycl-f16-llama-cpp-281e1ee481b6-stack-7c301a7ba437"


@pytest.mark.parametrize("argv,expected,command", [
    ([f"{_B}/lib/ld.so", f"{_B}/llama-cpp-fallback", "--addr", "127.0.0.1:42245"],
     "llama-cpp-fallback", "llama-cpp-fallback"),
    ([f"{_B}/lib/ld.so", "--library-path", f"{_B}/lib", "--inhibit-cache", "--argv0", "x",
      f"{_B}/llama-cpp-fallback", "--addr", "127.0.0.1:1"], "llama-cpp-fallback", "llama-cpp-fallback"),
    (["/lib64/ld-linux-x86-64.so.2", "/app/llama-server", "-m", "/models/bge-m3-FP16.gguf"],
     "bge-m3-FP16", "llama-server"),
    (["/lib/ld-musl-x86_64.so.1", "/usr/bin/some-monitor"], "some-monitor", "some-monitor"),
    ([f"{_B}/lib/ld.so"], "ld.so", "ld.so"),
    ([f"{_B}/lib/ld.so", "--list"], "ld.so", "ld.so"),
])
def test_a_program_a_loader_ran_is_labelled_as_itself(argv, expected, command, tmp_path):
    assert gp.label(argv, tmp_path) == expected
    assert gp._command(argv) == command


def test_an_ollama_blob_is_named_by_its_manifest(proc):
    root = proc / "1034812" / "root"
    blob = f"/root/.ollama/models/blobs/sha256-{BLOB}"
    assert gp.label(["/usr/lib/ollama/llama-server", "--model", blob], root) == "qwen3:8b (ollama)"
    # a blob no manifest names still says what it is
    other = "/root/.ollama/models/blobs/sha256-" + "0" * 64
    assert gp.label(["/usr/lib/ollama/llama-server", "--model", other], root) == \
        "sha256-000000000000… (ollama)"


# ---------------------------------------------------------------- the scan

def test_scan_sums_each_process_once_per_client_largest_first(proc):
    procs = gp.scan()[PDEV]
    assert [p.pid for p in procs] == [9317, 978631, 1034812]
    qwen, madlad, ollama = procs
    assert qwen.vram == (9586248 + 144) * 1024, "fd 4 is a dup of fd 3's client"
    assert qwen.host == (3974600 + 125568 + 4520 + 64896) * 1024
    assert (qwen.label, qwen.command, qwen.container) == \
        ("Qwen3-Embedding-4B-Q4_K_M", "llama-server", QWEN_ID[:12])
    assert (madlad.label, madlad.container) == ("madlad-translate", "translate-gpu-madlad")
    assert (ollama.label, ollama.vram, ollama.container) == \
        ("qwen3:8b (ollama)", 6329720 * 1024, OLLAMA_ID[:12])


def test_scan_leaves_out_clients_that_hold_nothing(proc):
    assert 555 not in {p.pid for p in gp.scan()[PDEV]}


def test_scan_skips_a_process_it_may_not_read(proc, monkeypatch):
    real = os.listdir

    def listdir(path):
        if str(path).endswith(os.path.join("978631", "fd")):
            raise PermissionError(13, "Permission denied")
        return real(path)
    monkeypatch.setattr(gp.os, "listdir", listdir)
    assert [p.pid for p in gp.scan()[PDEV]] == [9317, 1034812]


def test_a_process_refused_is_counted_and_the_snapshot_says_why(sysfs, proc, monkeypatch):
    """The node, 2026-11-11: the probe ran without CAP_SYS_PTRACE, every
    process list came back empty, and nothing said so. A refusal — of the
    open files or of one descriptor's fdinfo — is counted, and the snapshot
    names the capability that lifts it."""
    real_listdir, real_read = os.listdir, Path.read_text

    def listdir(path):
        if str(path).endswith(os.path.join("978631", "fd")):
            raise PermissionError(13, "Permission denied")
        return real_listdir(path)

    def read_text(self, *a, **k):
        if "fdinfo" in str(self) and "1034812" in str(self):
            raise PermissionError(13, "Permission denied")
        return real_read(self, *a, **k)
    monkeypatch.setattr(gp.os, "listdir", listdir)
    monkeypatch.setattr(Path, "read_text", read_text)
    denied: list[int] = []
    assert [p.pid for p in gp.scan(denied)[PDEV]] == [9317]
    assert sorted(denied) == [978631, 1034812]
    # WHAT THE PAGE SAYS is about MODELS and card memory, never a count of
    # processes (operator, 2026-11-11: "It's likely listing the processes on
    # CPU, only models on IGPU shall be considered, also the interface shall
    # mention only 'models' not 'processes'"): only memory a card holds for no
    # model read is named, with the cause
    from dataclasses import replace
    card = gpu.GpuDevice("card0", PDEV, "xe", "8086", "e223", None, "Arc Pro B70", 32 << 30, 6 << 30)
    note = gp.unread_note(2, (card,), capable=False)
    assert "6.00 GiB on Arc Pro B70" in note and "CAP_SYS_PTRACE" in note and "process" not in note
    assert "another container" in gp.unread_note(2, (card,), capable=True), "granted: the cause is not the cap"
    assert gp.unread_note(2, (replace(card, vram_used=0),), capable=False) is None, \
        "processes on the CPU hold nothing on a card: nothing to say"
    assert gp.unread_note(0, (card,), capable=False) is None


def test_a_probe_that_reads_everything_says_nothing_of_it(sysfs, proc):
    assert not [n for n in gp.snapshot().notes if "may not read" in n]


def test_a_process_outside_any_container_is_the_hosts(tmp_path):
    d = tmp_path / "1"
    d.mkdir()
    (d / "cgroup").write_text("0::/system.slice/ssh.service\n")
    assert gp.container(d) == "host"
    (d / "cgroup").write_text("0::/../../init.scope\n")        # from inside a namespace
    assert gp.container(d) == "host"


# ---------------------------------------------------------------- the cards

PCI_IDS = (
    "# pci.ids\n"
    "1002  Advanced Micro Devices, Inc. [AMD/ATI]\n"
    "\t164e  Raphael [Radeon 610M]\n"
    "\t\t1849 364e  a subsystem\n"
    "1234  Decoy\n"
    "\te223  not the Intel one\n"
    "8086  Intel Corporation\n"
    "\te20b  Battlemage G21 [Arc B580]\n"
    "\t\t8086 1701  a subsystem\n"
    "\te223  Battlemage G31 [Arc Pro B70]\n"
    "\n"
    "C 00  Unclassified device\n")


def test_pci_name_reads_the_device_inside_its_own_vendor(tmp_path, monkeypatch):
    ids = tmp_path / "pci.ids"
    ids.write_text(PCI_IDS)
    monkeypatch.setattr(gp, "PCI_IDS_PATHS", (tmp_path / "missing", ids))
    assert gp.pci_name("8086", "e223") == ("Intel Corporation", "Battlemage G31 [Arc Pro B70]")
    assert gp.pci_name("1002", "164e") == ("Advanced Micro Devices, Inc. [AMD/ATI]",
                                           "Raphael [Radeon 610M]")
    assert gp.pci_name("8086", "ffff") == ("Intel Corporation", None)
    assert gp.pci_name("abcd", "e223") == (None, None)


def test_the_ioctl_number_is_xes_device_query():
    assert gp._XE_QUERY.size == 40 and gp._XE_REGION.size == 88
    assert gp.DRM_IOCTL_XE_DEVICE_QUERY == (3 << 30) | (40 << 16) | (ord("d") << 8) | 0x40


def _fake_xe(monkeypatch, regions: list[tuple[int, int, int]]) -> list[int]:
    """The kernel's side of the two-call query: the size, then the data."""
    payload = gp._XE_REGIONS.pack(len(regions), 0) + b"".join(
        gp._XE_REGION.pack(cls, i, 4096, total, used, total, 0)
        for i, (cls, total, used) in enumerate(regions))
    calls: list[int] = []

    def ioctl(fd, request, buf, mutate):
        assert request == gp.DRM_IOCTL_XE_DEVICE_QUERY and mutate
        ext, query, size, data, r0, r1 = gp._XE_QUERY.unpack(buf)
        assert query == gp.XE_QUERY_MEM_REGIONS
        calls.append(size)
        if size == 0:
            buf[:] = gp._XE_QUERY.pack(ext, query, len(payload), data, r0, r1)
        else:
            assert size == len(payload)
            ctypes.memmove(data, payload, size)
        return 0
    monkeypatch.setattr(gp, "_ioctl", ioctl)
    return calls


@pytest.fixture
def sysfs(tmp_path, monkeypatch) -> Path:
    """card0 the Arc (xe) with its connector, card1 the iGPU (amdgpu)."""
    sys_ = tmp_path / "sys"
    drm = sys_ / "class" / "drm"
    drm.mkdir(parents=True)
    for card, pdev, driver, vendor, device in (("card0", PDEV, "xe", "0x8086", "0xe223"),
                                              ("card1", "0000:13:00.0", "amdgpu", "0x1002", "0x164e")):
        dev = sys_ / "devices" / "pci0000:00" / pdev
        (dev / "drm").mkdir(parents=True)
        drivers = sys_ / "bus" / "pci" / "drivers" / driver
        drivers.mkdir(parents=True)
        os.symlink(drivers, dev / "driver")
        (dev / "vendor").write_text(vendor + "\n")
        (dev / "device").write_text(device + "\n")
        (drm / card).mkdir()
        os.symlink(dev, drm / card / "device")
    (sys_ / "devices" / "pci0000:00" / PDEV / "drm" / "renderD128").mkdir()
    (sys_ / "devices" / "pci0000:00" / "0000:13:00.0" / "mem_info_vram_total").write_text("536870912\n")
    (sys_ / "devices" / "pci0000:00" / "0000:13:00.0" / "mem_info_vram_used").write_text("41943040\n")
    (drm / "card0-DP-1").mkdir()
    (drm / "renderD128").mkdir()
    dri = tmp_path / "dev" / "dri"
    dri.mkdir(parents=True)
    (dri / "renderD128").write_bytes(b"")
    ids = tmp_path / "pci.ids"
    ids.write_text(PCI_IDS)
    monkeypatch.setattr(gp, "SYS_DRM", drm)
    monkeypatch.setattr(gp, "DEV_DRI", dri)
    monkeypatch.setattr(gp, "PCI_IDS_PATHS", (ids,))
    return sys_


def test_xe_vram_sums_the_vram_regions_and_skips_system_memory(sysfs, monkeypatch, tmp_path):
    calls = _fake_xe(monkeypatch, [(0, 64 << 30, 1 << 30),                # system memory
                                   (1, 34242297856, 25730179072)])       # vram0
    assert gp.xe_vram(tmp_path / "dev" / "dri" / "renderD128") == (34242297856, 25730179072)
    assert calls[0] == 0 and calls[1] == 8 + 2 * 88


def test_perfmon_is_read_from_the_effective_set():
    assert not gp.perfmon_capable("CapEff:\t00000000a80425fb\n")        # docker's default set
    assert gp.perfmon_capable("CapEff:\t00000040a80425fb\n")            # + PERFMON
    assert gp.perfmon_capable("CapEff:\t00000000a82425fb\n")            # + SYS_ADMIN
    assert not gp.perfmon_capable("Name:\tpython\n")


def test_snapshot_is_every_card_with_its_processes(sysfs, proc, monkeypatch):
    _fake_xe(monkeypatch, [(1, 34242297856, 25730179072)])
    monkeypatch.setattr(gp, "perfmon_capable", lambda status=None: True)
    snap = gp.snapshot()
    assert [d.card for d in snap.devices] == ["card0", "card1"], "the connector is no card"
    arc, igpu = snap.devices
    assert (arc.pdev, arc.driver, arc.vendor_id, arc.device_id) == (PDEV, "xe", "8086", "e223")
    assert arc.name == "Battlemage G31 [Arc Pro B70]"
    assert (arc.vram_total, arc.vram_used) == (34242297856, 25730179072)
    assert [p.pid for p in arc.processes] == [9317, 978631, 1034812]
    assert (igpu.driver, igpu.vram_total, igpu.vram_used, igpu.processes) == \
        ("amdgpu", 536870912, 41943040, ())
    assert snap.notes == ()
    assert gpu.from_json(json.loads(json.dumps(gpu.to_json(snap)))) == snap


def test_without_perfmon_used_is_left_to_the_processes_sum(sysfs, proc, monkeypatch):
    _fake_xe(monkeypatch, [(1, 34242297856, 0)])
    monkeypatch.setattr(gp, "perfmon_capable", lambda status=None: False)
    arc = gp.snapshot().devices[0]
    assert arc.vram_total == 34242297856 and arc.vram_used is None
    assert arc.used == arc.attributed
    assert any("CAP_PERFMON" in n for n in gp.snapshot().notes)


def test_a_failed_query_is_a_note_not_a_failure(sysfs, proc, monkeypatch):
    def ioctl(*a):
        raise OSError(25, "Inappropriate ioctl for device")
    monkeypatch.setattr(gp, "_ioctl", ioctl)
    snap = gp.snapshot()
    assert snap.devices[0].vram_total is None and snap.devices[0].processes
    assert any("memory query failed" in n for n in snap.notes)


# ---------------------------------------------------------------- the service

@pytest.fixture
def served(monkeypatch):
    snap = gpu.GpuSnapshot(devices=(gpu.GpuDevice(
        card="card0", pdev=PDEV, driver="xe", vendor_id="8086", device_id="e223",
        vendor="Intel Corporation", name="Battlemage G31 [Arc Pro B70]",
        vram_total=100, vram_used=40,
        processes=(gpu.GpuProcess(1, "bge-m3", "llama-server", "abc", 30, 5),)),))
    state = {"snapshot": snap}

    def snapshot():
        if isinstance(state["snapshot"], Exception):
            raise state["snapshot"]
        return state["snapshot"]
    monkeypatch.setattr(gp, "snapshot", snapshot)
    server = gp.ThreadingHTTPServer(("127.0.0.1", 0), gp._Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", state
    server.shutdown()
    server.server_close()


def test_the_service_answers_gpu_and_health(served):
    url, state = served
    with urllib.request.urlopen(url + "/gpu", timeout=5) as r:
        assert r.headers["Content-Type"] == "application/json"
        assert gpu.from_json(json.load(r)) == state["snapshot"]
    with urllib.request.urlopen(url + "/health", timeout=5) as r:
        assert r.read() == b"ok"
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(url + "/nope", timeout=5)
    assert e.value.code == 404


def test_a_failing_read_is_a_500_that_says_why(served):
    url, state = served
    state["snapshot"] = RuntimeError("proc vanished")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(url + "/gpu", timeout=5)
    assert e.value.code == 500 and "proc vanished" in json.load(e.value)["error"]


def test_once_prints_one_snapshot(monkeypatch, capsys):
    snap = gpu.GpuSnapshot(devices=(), notes=("n",))
    monkeypatch.setattr(gp, "snapshot", lambda: snap)
    assert gp.main(["--once"]) == 0
    assert gpu.from_json(json.loads(capsys.readouterr().out)) == snap


def test_the_service_stops_cleanly_on_sigterm():
    """`docker stop` sends SIGTERM: a stateless reader leaves at once, 0."""
    import signal
    import subprocess
    import sys
    child =subprocess.Popen([sys.executable, "-m", "app.gpu_probe", "--port", "0"],
                             stderr=subprocess.PIPE, text=True)
    try:
        assert "serving" in child.stderr.readline()
        child.send_signal(signal.SIGTERM)
        assert child.wait(timeout=10) == 0
    finally:
        if child.poll() is None:
            child.kill()


def test_the_region_struct_matches_the_uapi_layout():
    raw = struct.pack("<HHIQQQQ", 1, 0, 65536, 10, 4, 10, 2) + bytes(48)
    assert gp._XE_REGION.unpack(raw) == (1, 0, 65536, 10, 4, 10, 2)


def test_a_python_server_that_names_its_weights_is_labelled_by_them(tmp_path):
    """After the model pool took the models over, the panel showed two rows called
    "servers.launch" — 6.2 GB and 432 MB of the card — because the model pool starts its
    torch and OpenVINO servers through one launcher and a python process was
    labelled by its module (operator, 2026-09-19: "check what models are
    servers.launch")."""
    from app.engines import gpu_probe
    madlad = ["/opt/venv-madlad/bin/python", "-m", "servers.launch", "madlad", "--weights",
              "/models/madlad/madlad400-3b-mt-bf16", "--device", "xpu", "--port", "10008"]
    rerank = ["/opt/venv-medcpt/bin/python", "-m", "servers.launch", "medcpt",
              "--weights=/models/medcpt/medcpt-cross-ov", "--device", "xpu"]
    assert gpu_probe.label(madlad, tmp_path) == "madlad400-3b-mt-bf16"
    assert gpu_probe.label(rerank, tmp_path) == "medcpt-cross-ov"
    # a python process that names no weights keeps the label it had
    assert gpu_probe.label(["python3", "-m", "app.worker"], tmp_path) == "app.node.worker"
    # and `-m` is never read as a model for python: it is the module
    assert gpu_probe.label(["python", "-m", "uvicorn", "app.surfaces.api:app"], tmp_path) == "uvicorn"


# ---------------------------------------------------------------- host memory, split

STATUS = ("Name:\tllama-server\nVmRSS:\t 1092608 kB\nRssAnon:\t  402432 kB\n"
          "RssFile:\t  672768 kB\nRssShmem:\t   17408 kB\nThreads:\t9\n")


def test_a_process_host_memory_is_split_into_what_it_owns_and_what_it_mapped(proc):
    """Operator, 2026-09-20: "separate real RAM occupancy from memory mapped
    RAM". bge-m3 right after a load read 1,067 MiB resident, 657 of them the
    model FILE seen through a mapping — page cache the kernel takes back by
    itself (an hour later: 22 MiB). One figure for both made a model look as
    large as its file."""
    (proc / "9317" / "status").write_text(STATUS)
    assert gp.host_memory(proc / "9317") == ((402432 + 17408) * 1024, 672768 * 1024)
    qwen = gp.scan()[PDEV][0]
    assert (qwen.pid, qwen.ram, qwen.mapped) == (9317, (402432 + 17408) * 1024, 672768 * 1024)


def test_with_no_split_from_the_kernel_nothing_is_guessed(proc):
    (proc / "9317" / "status").write_text("Name:\tllama-server\nVmRSS:\t 1092608 kB\n")
    assert gp.host_memory(proc / "9317") == (None, None), "VmRSS alone is the sum: not a split"
    assert gp.host_memory(proc / "978631") == (None, None), "no status file: the process is gone"
    madlad = gp.scan()[PDEV][1]
    assert (madlad.ram, madlad.mapped) == (None, None) and madlad.vram > 0, "still listed"


# ---------------------------------------------------------------- the pid as its container numbers it

def test_a_process_pid_in_its_own_namespace_is_read_for_the_resident_keeper(proc):
    """docs/notes/stt-on-igpu.md: LocalAI's `/system` gives a backend's pid
    as LocalAI's container numbers it; the probe sees the host's. `NSpid`'s
    last field is the former — how app/engines/resident.py tells on which card a
    model is."""
    (proc / "9317" / "status").write_text(STATUS + "NSpid:\t9317\t4211\n")
    assert gp.ns_pid(proc / "9317") == 4211
    (proc / "978631" / "status").write_text("Name:\tserver\nNSpid:\t978631\n")
    assert gp.ns_pid(proc / "978631") == 978631, "outside a container: the host's pid"
    assert gp.ns_pid(proc / "1034812") is None, "no status: not read"
    got = {p.pid: p.ns_pid for p in gp.scan()[PDEV]}
    assert got == {9317: 4211, 978631: 978631, 1034812: None}
    # it travels to the web and the worker, and an older probe's answer still reads
    snap = gpu.GpuSnapshot(devices=(gpu.GpuDevice("card1", PDEV, "xe", "0x8086", "0xe223", None, None, 1, 1,
                                                  processes=tuple(gp.scan()[PDEV])),))
    back = gpu.from_json(json.loads(json.dumps(gpu.to_json(snap))))
    assert [p.ns_pid for p in back.devices[0].processes] == [4211, 978631, None]


@pytest.mark.parametrize("path", ["deploy/docker/compose.yaml", "deploy/truenas-app.yaml"])
def test_the_probe_is_deployed_able_to_read_the_processes(path):
    """The node, 2026-11-11: without CAP_SYS_PTRACE the probe read no
    process's GPU files, and every model was shown on the largest card."""
    import yaml
    root = Path(__file__).resolve().parents[1]
    probe = yaml.safe_load((root / path).read_text())["services"]["gpu-probe"]
    assert {"PERFMON", "SYS_PTRACE"} <= set(probe["cap_add"])
    assert probe["pid"] == "host" and probe["read_only"] is True


def test_amdgpu_says_whether_the_card_is_part_of_the_processor(tmp_path):
    """AMDGPU_INFO_DEV_INFO's ids_flags, AMDGPU_IDS_FLAGS_FUSION (as nvtop
    reads it): the Radeon 610M is integrated, a dedicated card is not."""
    import ctypes
    import struct
    from app.engines import gpu_memory
    node = tmp_path / "renderD129"
    node.write_bytes(b"")
    asked = []

    def ioctl_with(flags):
        def ioctl(fd, request, head, mutate):
            ptr, size, query = struct.unpack_from("<QII", head)
            asked.append((request, size, query))
            ctypes.memmove(ptr + gpu_memory._DEV_INFO_IDS_FLAGS, struct.pack("<Q", flags), 8)
        return ioctl
    assert gpu_memory.amdgpu_integrated(node, ioctl=ioctl_with(0x1 | 0x4)) is True
    assert gpu_memory.amdgpu_integrated(node, ioctl=ioctl_with(0x4)) is False
    assert asked[0] == (0x40206445, 144, 0x16), "DRM_IOCTL_AMDGPU_INFO, the struct to ids_flags, DEV_INFO"


def test_the_probe_tells_an_integrated_card_and_says_when_it_cannot(tmp_path, monkeypatch):
    from app.engines import gpu_memory
    card = tmp_path / "card1"
    (card / "device" / "drm" / "renderD129").mkdir(parents=True)
    notes: list[str] = []
    monkeypatch.setattr(gpu_memory, "amdgpu_integrated", lambda render, ioctl=None: True)
    assert gp.card_integrated(card, "amdgpu", 512 << 20, notes) is True
    assert gp.card_integrated(card, "xe", 0, notes) is True, "no VRAM region of its own"
    assert gp.card_integrated(card, "xe", 32 << 30, notes) is False
    assert gp.card_integrated(card, "i915", None, notes) is None

    def refused(render, ioctl=None):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(gpu_memory, "amdgpu_integrated", refused)
    assert gp.card_integrated(card, "amdgpu", 512 << 20, notes) is None
    assert notes and "could not be asked" in notes[0]


def test_a_gpu_clients_parents_are_read_in_its_own_namespace(proc):
    """München, 2026-11-11: a vega- model's /system pid is its wrapper's; the
    probe gives each GPU client's parents, as its container numbers them, up
    to the container's edge."""
    for pid, ns, ppid in ((9317, "9317\t4732", 9316), (9316, "9316\t4730", 9315),
                          (9315, "9315\t4729", 9300), (9300, "9300\t7", 9000), (9000, "9000", 1)):
        d = proc / str(pid)
        d.mkdir(exist_ok=True)
        (d / "status").write_text(f"Name:\tx\nPPid:\t{ppid}\nNSpid:\t{ns}\n")
    assert gp.ns_ancestors(proc / "9317") == (4730, 4729, 7), "stops at the host's process"
    assert gp.ns_ancestors(proc / "9000") == (), "outside a container, its parent is init"
    assert gp.ns_ancestors(proc / "424242") == (), "gone: nothing"


# ---------------------------------------------------------------- the walk
# The node, 2026-12-15: GET /gpu took ~1.05 s at rest walking 1,491 processes'
# 10,909 descriptors to find six that hold the card, against the worker's 1.5 s
# bound; busy minutes passed it and the room check read "the card cannot be
# read". The walk runs once per WALK_S; a reading opens what it cannot settle.

def _opened(monkeypatch) -> list[int]:
    """The pids whose descriptors are listed from here on."""
    seen: list[int] = []
    real = os.listdir

    def listdir(path):
        if Path(path).name == "fd":
            seen.append(int(Path(path).parent.name))
        return real(path)
    monkeypatch.setattr(gp.os, "listdir", listdir)
    return seen


def test_after_a_walk_a_reading_opens_only_the_holders_and_the_new(proc, monkeypatch):
    before = gp.scan()
    w = gp.walk()
    assert w.dri == {9317, 978631, 1034812, 555}, "sshd holds no /dev/dri; 555 holds one, empty"
    opened = _opened(monkeypatch)
    assert gp.scan() == before, "the same answer"
    assert sorted(opened) == [555, 9317, 978631, 1034812], "sshd (777) not opened"
    # a process started since the walk is opened by every reading — a model
    # server among them shows at once
    _process(proc, 888, ["/usr/bin/sleep"], "0::/", {"3": ("socket:[1]", "pos:\t0\n")})
    _process(proc, 999, ["/app/llama-server", "-m", "/models/new.gguf"], "0::/",
             {"3": ("/dev/dri/renderD128", xe_fdinfo(5, 1024))})
    opened.clear()
    assert 999 in {p.pid for p in gp.scan()[PDEV]}
    assert sorted(opened) == [555, 888, 999, 9317, 978631, 1034812]


def test_an_old_process_that_opens_the_card_shows_from_the_next_walk(proc):
    gp.walk()
    os.symlink("/dev/dri/renderD128", proc / "777" / "fd" / "4")
    (proc / "777" / "fdinfo" / "4").write_text(xe_fdinfo(11, 2048))
    assert 777 not in {p.pid for p in gp.scan()[PDEV]}, "within WALK_S: the bound"
    gp.walk()
    assert 777 in {p.pid for p in gp.scan()[PDEV]}


def test_a_new_process_is_read_for_its_first_walks_then_left_to_the_walk(proc, monkeypatch):
    gp.walk()                               # the baseline: nothing in it is new
    _process(proc, 888, ["/usr/bin/llama-server"], "0::/", {"3": ("socket:[1]", "pos:\t0\n")})
    for _ in range(gp.YOUNG_WALKS):
        w = gp.walk()
        assert gp.to_read(["888"]) == ["888"], f"young after {w.listed[888]} walks"
    # a model server opens the card a few seconds after it starts, when asked
    # to load: a walk between the two must not hide it
    os.symlink("/dev/dri/renderD128", proc / "888" / "fd" / "4")
    (proc / "888" / "fdinfo" / "4").write_text(xe_fdinfo(12, 4096))
    assert 888 in {p.pid for p in gp.scan()[PDEV]}
    os.unlink(proc / "888" / "fd" / "4")
    w = gp.walk()
    assert w.listed[888] == gp.YOUNG_WALKS + 1 and gp.to_read(["888"]) == []


def test_before_any_walk_or_after_a_stale_one_every_process_is_opened(proc, monkeypatch):
    from dataclasses import replace
    opened = _opened(monkeypatch)
    gp.scan()
    assert 777 in opened, "no walk yet: everything, as before the walk existed"
    monkeypatch.setattr(gp.os, "listdir", os.listdir)
    w = gp.walk()
    monkeypatch.setattr(gp, "_walked", replace(w, at=w.at - gp.STALE_S - 1))
    opened = _opened(monkeypatch)
    gp.scan()
    assert 777 in opened, "a walk past STALE_S is not trusted"


def test_a_process_refused_by_the_walk_is_still_counted_refused(proc, monkeypatch):
    real_listdir, real_read = os.listdir, Path.read_text

    def listdir(path):
        if str(path).endswith(os.path.join("978631", "fd")):
            raise PermissionError(13, "Permission denied")
        return real_listdir(path)

    def read_text(self, *a, **k):
        if "fdinfo" in str(self) and "1034812" in str(self):
            raise PermissionError(13, "Permission denied")
        return real_read(self, *a, **k)
    monkeypatch.setattr(gp.os, "listdir", listdir)
    monkeypatch.setattr(Path, "read_text", read_text)
    w = gp.walk()
    assert 978631 in w.refused and 978631 not in w.dri, "refused by the walk: no holder"
    opened = _opened(monkeypatch)
    denied: list[int] = []
    assert [p.pid for p in gp.scan(denied)[PDEV]] == [9317]
    assert sorted(denied) == [978631, 1034812], "counted refused as before"
    assert 978631 not in opened, "not opened again: it would refuse the same way"
    # one refused at a descriptor's fdinfo is a holder the walk saw: read, and
    # counted by the reading itself, once
    assert 1034812 in w.dri and 1034812 in opened and denied.count(1034812) == 1


def test_a_refuser_too_new_to_be_judged_is_opened_and_counted_once(proc, monkeypatch):
    gp.walk()
    _process(proc, 888, ["/usr/bin/sleep"], "0::/", {"3": ("socket:[1]", "pos:\t0\n")})
    real = os.listdir

    def listdir(path):
        if str(path).endswith(os.path.join("888", "fd")):
            raise PermissionError(13, "Permission denied")
        return real(path)
    monkeypatch.setattr(gp.os, "listdir", listdir)
    assert 888 in gp.walk().refused and gp.to_read(["888"]) == ["888"], "young: opened"
    denied: list[int] = []
    gp.scan(denied)
    assert denied == [888], "refused by the reading; not counted a second time"


def test_a_refuser_that_becomes_readable_is_read_from_the_next_walk(proc, monkeypatch):
    real = os.listdir
    refusing = {"on": True}

    def listdir(path):
        if refusing["on"] and str(path).endswith(os.path.join("777", "fd")):
            raise PermissionError(13, "Permission denied")
        return real(path)
    monkeypatch.setattr(gp.os, "listdir", listdir)
    gp.walk()
    os.symlink("/dev/dri/renderD128", proc / "777" / "fd" / "4")
    (proc / "777" / "fdinfo" / "4").write_text(xe_fdinfo(11, 2048))
    refusing["on"] = False
    denied: list[int] = []
    assert 777 not in {p.pid for p in gp.scan(denied)[PDEV]} and denied == [777], "within WALK_S"
    gp.walk()
    denied.clear()
    assert 777 in {p.pid for p in gp.scan(denied)[PDEV]} and denied == []


def test_the_busy_sampler_opens_what_the_walk_leaves_it(proc, monkeypatch):
    from app.engines import gpu_busy
    full = gpu_busy.drm_files(proc, gp.holder)
    gp.walk()
    opened = _opened(monkeypatch)
    narrowed = gpu_busy.drm_files(proc, gp.holder, select=gp.to_read)
    assert sorted(narrowed, key=str) == sorted(full, key=str)
    assert 777 not in opened


def test_the_busy_sampler_counts_the_walks_refusers_unread_as_before(proc, monkeypatch):
    from app.engines import gpu_busy
    real = os.listdir

    def listdir(path):
        if str(path).endswith(os.path.join("777", "fd")):
            raise PermissionError(13, "Permission denied")
        return real(path)
    monkeypatch.setattr(gp.os, "listdir", listdir)
    full = gpu_busy.drm_files(proc, gp.holder)
    assert full.unreadable == 1
    gp.walk()
    seen: list[str] = []
    narrowed = gpu_busy.drm_files(
        proc, gp.holder, select=lambda n: (seen.extend(gp.to_read(n)) or gp.to_read(n)),
        refused=lambda names, read: len(gp.refused_unread(names, read)))
    assert "777" not in seen, "not opened"
    assert narrowed.unreadable == 1 and sorted(narrowed, key=str) == sorted(full, key=str)
    assert gpu_busy.drm_files(proc, gp.holder, select=gp.to_read).unreadable == 0, \
        "without the count the refuser would vanish from the note"


def test_the_walker_walks_on_a_beat_and_outlives_a_failed_walk(monkeypatch, capsys):
    stop, calls = threading.Event(), []

    def walk():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("gone")
        if len(calls) == 3:
            stop.set()
    monkeypatch.setattr(gp, "walk", walk)
    gp.walker(stop, every_s=0.0)
    assert len(calls) == 3
    assert "walk failed: OSError: gone" in capsys.readouterr().err
