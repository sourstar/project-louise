"""The ROCm a run on an AMD card is made of is the ROCm the backend MAPPED (vega_wrapper.ROCM_LIBRARIES),
never the image's dpkg packages. Perugia, 2026-12-19: engine 38dd8c273a85 built on the ROCm 10.4 nightly
carries its own HIP, HSA and BLAS in lib/, and its gate statement's driver line named the container's dpkg
ROCm 7.2.1, a runtime that did not run."""
from __future__ import annotations

from pathlib import Path

from app.vega.procfs import ProcFS
from tests.vega.test_nvidia import _process
from tests.vega.test_wrapper_logic import vw

LIB = "/backends/louise-rocm-llama-cpp-38dd8c273a85-rocm-10.4-nightly/lib"


def test_the_rocm_libraries_are_the_ones_the_backend_mapped(tmp_path):
    _process(tmp_path, 10, ["/dev/dxg"], maps=[
        f"{LIB}/libamdhip64.so.7.13.0",
        f"{LIB}/libhsa-runtime64.so.1.21.0",
        f"{LIB}/librocdxg.so.1.2.2",
        f"{LIB}/libhipblaslt.so.1.3",
        f"{LIB}/librocblas.so.5.3",
        f"{LIB}/libhipblas.so.3",
        f"{LIB}/libamd_comgr.so.3",
        f"{LIB}/libggml-hip.so",
        f"{LIB}/libggml-base.so",
        "/usr/lib/x86_64-linux-gnu/libc.so.6",
        "/usr/lib/libdxcore.so",
        f"{LIB}/rocblas/library/TensileLibrary_lazy_gfx1200.co"])
    _process(tmp_path, 11, [], maps=[f"{LIB}/libamdhip64.so.7.13.0 (deleted)"])
    got = [p.name for p in vw.rocm_libraries([10, 11], ProcFS(tmp_path))]
    assert got == ["libamd_comgr.so.3", "libamdhip64.so.7.13.0", "libhipblas.so.3", "libhipblaslt.so.1.3",
                   "libhsa-runtime64.so.1.21.0", "librocblas.so.5.3", "librocdxg.so.1.2.2"], \
        "each once; ROCm's shared objects, not ggml's, libc's, the WSL bridge's or a kernel file"


def test_a_card_run_without_rocm_reads_none(tmp_path):
    """An Intel or NVIDIA backend maps no ROCm: its driver is read as before."""
    _process(tmp_path, 10, ["/dev/dri/renderD128"], maps=[
        "/backends/sycl/lib/libze_intel_gpu.so.1.15.39122", "/backends/sycl/lib/libggml-sycl.so"])
    assert vw.rocm_libraries([10], ProcFS(tmp_path)) == []


def test_the_load_states_the_mapped_rocm_and_never_dpkgs():
    src = Path(vw.__file__).read_text(encoding="utf-8")
    branch = src[src.index("elif device != CPU and (rocm := rocm_libraries("):]
    branch = branch[:branch.index("elif device != CPU:")]
    assert "runtime = driver_lines(rocm, self.files)" in branch
    assert "runtime_lines(" not in branch
