"""The node's latest engine on the AMD card (2026-12-16, "port the latest
engine for the AMD GPU as well. We are going to resume Perugia dummy node,
test node"): deploy/localai/llama-cpp/build.sh's `hipblas` variant builds
our series from source on ROCm 10.1, pinned (then "move to it": what
LocalAI v5.2.0 builds on, whose runtime carries the WSL2 bridge itself;
upstream's builder is a moving tag), for gfx1200 alone; deploy/localai/server/build.sh builds the v5.2.0 server
with our server series on the same ROCm; deploy/localai-desktop installs
the engine under a name VeGa's wrapper reads AMD's deterministic mode from.
`PLAN_ONLY=1` prints what would be built and stops: nothing here needs
docker or the network."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
ENGINE_BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
SERVER_BUILD = ROOT / "deploy" / "localai" / "server" / "build.sh"
PATCHES = ROOT / "deploy" / "localai" / "patches"
DESKTOP = ROOT / "deploy" / "localai-desktop"
SERIES = PATCHES / "staged" / "engine-520-figures-cpu.series"
ROCM_101 = ("rocm/dev-ubuntu-24.04:10.1.0-full"
            "@sha256:5ed1362ea542a928651e4c710b44024ebe98870f74159cb70f0265aec8ef0abe")

sys.path.insert(0, str(ROOT / "deploy" / "vega"))
import vega_wrapper as vw  # noqa: E402


def _run(script: Path, *args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(["sh", str(script), *args], cwd=ROOT, capture_output=True, text=True,
                          env=dict(os.environ, **env))


def _plan(script: Path, *args: str, **env: str) -> dict[str, str]:
    r = _run(script, *args, PLAN_ONLY="1", **env)
    assert r.returncode == 0, r.stderr
    return dict(line.split(" ", 1) for line in r.stdout.splitlines() if line)


def _digest(series: Path) -> str:
    r = _run(ENGINE_BUILD, "cpu", "/nonexistent-out", SERIES_FILE=str(series), NAME_ONLY="1")
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_the_amd_engine_is_built_from_source_on_the_pinned_rocm_for_gfx1200():
    plan = _plan(ENGINE_BUILD, "hipblas", "/nonexistent-out", SERIES_FILE=str(SERIES))
    assert plan["name"] == f"hipblas-{_digest(SERIES)}-gfx1200"
    assert plan["builder_target"] == "builder-fromsource"
    assert plan["builder"] == plan["rocm_image"] == ROCM_101
    # upstream's own 10.1 package (LocalAI's install-base-deps.sh default)
    assert plan["rocm_packages"] == "amdrocm-blas-dev10.1"
    assert plan["amdgpu_targets"] == "gfx1200"


def test_other_targets_name_another_engine():
    plan = _plan(ENGINE_BUILD, "hipblas", "/nonexistent-out", SERIES_FILE=str(SERIES),
                 AMDGPU_TARGETS="gfx1200,gfx1201")
    assert plan["name"].endswith("-gfx1200+gfx1201") and plan["amdgpu_targets"] == "gfx1200,gfx1201"


@pytest.mark.parametrize("variant", ["cpu", "sycl_f16"])
def test_the_other_variants_keep_their_names_and_prebuilt_builder(variant):
    plan = _plan(ENGINE_BUILD, variant, "/nonexistent-out", SERIES_FILE=str(SERIES))
    assert plan["name"] == f"{variant}-{_digest(SERIES)}"
    assert plan["builder_target"] == "builder-prebuilt"
    assert "rocm_image" not in plan and "amdgpu_targets" not in plan


def test_gpu_targets_outside_hipblas_are_refused():
    r = _run(ENGINE_BUILD, "cpu", "/nonexistent-out", SERIES_FILE=str(SERIES),
             AMDGPU_TARGETS="gfx1200", PLAN_ONLY="1")
    assert r.returncode == 2 and "hipblas" in r.stderr


def test_the_server_is_built_on_the_same_rocm_from_the_newest_server_series():
    plan = _plan(SERVER_BUILD, "hipblas")
    assert re.fullmatch(r"louise-localai:hipblas-[0-9a-f]{12}", plan["tag"])
    assert plan["base_image"] == ROCM_101, "one ROCm for the server and the engine"
    assert plan["build_type"] == "hipblas"
    assert plan["rocm_packages"] == "amdrocm-blas-dev10.1"
    groups = _plan(SERVER_BUILD, "hipblas", SERIES_FILE=str(PATCHES / "v520" / "server-groups.series"))
    assert groups == plan, "server-groups.series is the default"
    base = (PATCHES / "v520" / "server-groups.series").read_text(encoding="utf-8")
    assert f"base {plan['base']}" in base.splitlines()


def test_the_server_cpu_variant_and_refusals():
    cpu = _plan(SERVER_BUILD, "cpu")
    assert cpu["base_image"] == "ubuntu:24.04" and cpu["build_type"] == "none"
    assert "rocm_packages" not in cpu
    assert cpu["tag"].rsplit("-", 1)[1] == _plan(SERVER_BUILD, "hipblas")["tag"].rsplit("-", 1)[1]
    assert _run(SERVER_BUILD, "sycl_f16", PLAN_ONLY="1").returncode == 2
    assert _run(SERVER_BUILD, "hipblas", PLAN_ONLY="1", SERIES_FILE="/nonexistent").returncode == 2  # a directory, here
    assert _run(SERVER_BUILD, "hipblas", PLAN_ONLY="1", SERIES_FILE="/no/such.series").returncode == 2


def _install_name() -> str:
    readme = (DESKTOP / "README.md").read_text(encoding="utf-8")
    names = set(re.findall(r'"name":"([^"]+)"', readme))
    assert len(names) == 1, names
    return names.pop()


def test_the_installed_engine_is_the_series_the_readme_builds_and_names_amds_mode():
    name = _install_name()
    readme = (DESKTOP / "README.md").read_text(encoding="utf-8")
    assert f"SERIES_FILE=deploy/localai/patches/staged/{SERIES.name}" in readme
    assert name == f"louise-rocm-llama-cpp-{_digest(SERIES)}-gfx1200"
    # VeGa's wrapper finds invariant 12's mode by the name's `rocm` token
    assert vw.determinism_env(name) == {"ROCBLAS_DEFAULT_ATOMICS_MODE": "0"}
    assert f"BACKEND={name}" in readme
    smoke = (DESKTOP / "smoke.sh").read_text(encoding="utf-8")
    assert "${LOUISE_ENGINE:-" + name + "}" in smoke


def _models() -> dict[str, dict]:
    return {p.name: yaml.safe_load(p.read_text(encoding="utf-8"))
            for p in sorted((DESKTOP / "models").glob("*.yaml"))}


def test_every_model_runs_on_our_engine_or_behind_vega():
    name = _install_name()
    for f, m in _models().items():
        assert m["backend"] in (name, "vega-louise-llama-cpp"), f


def test_every_card_model_carries_amds_mode_and_every_cpu_twin_hides_the_card():
    """CLAUDE.md invariant 12, as smoke.sh step 7 checks it once deployed."""
    for f, m in _models().items():
        env = m.get("env") or {}
        if m.get("gpu_layers") == 0:
            assert env.get("HIP_VISIBLE_DEVICES") == "-1", f
        else:
            assert env.get("ROCBLAS_DEFAULT_ATOMICS_MODE") == "0", f


def test_nemotron_names_the_renamed_weights_with_the_nodes_load_options():
    models = _models()
    card, cpu = models["vega-nemotron-3-embed-1b.yaml"], models["vega-nemotron-3-embed-1b-cpu.yaml"]
    for m in (card, cpu):
        assert m["parameters"]["model"] == "weights/llama-embed/nemotron-3.5.1-embed-1b-f16.gguf"
        assert m["embeddings"] is True and "parallel:1" in m["options"]
    node = json.loads((ROOT / "deploy" / "vega" / "stage" / "models"
                       / "vega-nemotron-3-embed-1b.yaml").read_text(encoding="utf-8"))

    def load(m: dict) -> dict:
        return {k: v for k, v in m.items() if k != "env"} | {
            "parameters": {k: v for k, v in m["parameters"].items() if k != "model"}}
    assert load(card) == load(node), "the node's load options, byte for byte"
    twin = load(cpu)
    assert twin.pop("gpu_layers") == 0 and twin.pop("name") == card["name"] + "-cpu"
    assert twin["options"] == card["options"] + ["no_op_offload:true"]
    twin["options"] = card["options"]
    assert twin == {k: v for k, v in load(card).items() if k not in ("gpu_layers", "name")}


def test_the_overlay_is_built_on_our_server_image():
    docker = (DESKTOP / "Dockerfile.localai").read_text(encoding="utf-8")
    froms = [line for line in docker.splitlines() if line.startswith("FROM ")]
    assert froms == ["FROM ${SERVER_IMAGE}"]
    assert docker.index("ARG SERVER_IMAGE") < docker.index("FROM ${SERVER_IMAGE}")


def test_the_overlay_links_rocms_own_bridge_and_no_longer_fetches_one():
    """ROCm 10.1 carries librocdxg (amdrocm-runtime10.1); the engine's bundled
    runtime loads it by name, so it is linked into /usr/lib, and the image is
    refused when it is not 10.1's. librocdxg 1.2.2's debs were for ROCm 7.2."""
    docker = (DESKTOP / "Dockerfile.localai").read_text(encoding="utf-8")
    code = "\n".join(line for line in docker.splitlines() if not line.lstrip().startswith("#"))
    assert "librocdxg/releases" not in code and "dpkg -i" not in code
    assert "test -e /opt/rocm/core-10.1/lib/librocdxg.so.1" in code
    assert "ln -sf /opt/rocm/core-10.1/lib/librocdxg.so.1 /usr/lib/librocdxg.so.1" in code
    assert "test -x /opt/rocm/bin/amd-smi" in code


def test_every_amd_smi_reader_uses_rocm_101s_own():
    """The shim LocalAI asks, VeGa's package (README step 4) and the smoke
    read the card with 10.1's amd-smi; the run names 10.1's runtime package."""
    shim = (DESKTOP / "rocm-smi-dxg").read_text(encoding="utf-8")
    readme = (DESKTOP / "README.md").read_text(encoding="utf-8")
    smoke = (DESKTOP / "smoke.sh").read_text(encoding="utf-8")
    assert 'AMD_SMI = "/opt/rocm/bin/amd-smi"' in shim
    assert "-e AMD_SMI=/opt/rocm/bin/amd-smi" in readme
    assert "-e RUNTIME_PACKAGES='[\"amdrocm-runtime10.1\"]'" in readme
    assert '"$localai" /opt/rocm/bin/amd-smi metric' in smoke
    assert '"$localai" test -e /usr/lib/librocdxg.so.1' in smoke
    for text in (shim, readme, smoke):
        assert "/opt/rocm-wsl" not in text and "rocdxg-roct" not in text


def test_the_shim_runs_amd_smi_from_its_own_prefix(tmp_path, monkeypatch):
    """10.1's amd-smi sits under /opt/rocm/core-10.1 (bin, lib, share/amd_smi,
    libexec/amdsmi_cli), reached through /opt/rocm/bin: the shim resolves the
    link and puts that prefix first, as app/vega/dxg.py does."""
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("rocm_smi_dxg", str(DESKTOP / "rocm-smi-dxg"))
    spec = importlib.util.spec_from_loader("rocm_smi_dxg", loader)
    shim = importlib.util.module_from_spec(spec)
    loader.exec_module(shim)
    prefix = tmp_path / "opt" / "rocm" / "core-10.1"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "amd-smi").write_text("", encoding="utf-8")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "amd-smi").symlink_to(prefix / "bin" / "amd-smi")
    monkeypatch.setattr(shim, "AMD_SMI", str(tmp_path / "bin" / "amd-smi"))
    monkeypatch.setenv("PYTHONPATH", "/elsewhere")
    env = shim.wsl_env()
    assert env["PATH"].split(":")[0] == f"{prefix}/bin"
    assert env["LD_LIBRARY_PATH"].split(":")[0] == f"{prefix}/lib"
    assert env["PYTHONPATH"].split(":")[:2] == [f"{prefix}/libexec/amdsmi_cli", f"{prefix}/share/amd_smi"]
