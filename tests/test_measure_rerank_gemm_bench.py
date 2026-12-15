"""tools/measure/rerank_gemm_bench.cpp: the nemotron reranker's matrix products timed every way the card can
run them (docs/notes/translator-choice.md, "Which would be fastest"; operator 2026-12-12: "Write the
benchmark and send it to München").

Held here without a SYCL compiler: the shapes are the model's (973 M weights a forward pass, the number the
note's arithmetic uses), every way the code runs is documented in its header, and the engine's dequantize
kernel is copied as the engine runs it. With one (icpx on PATH, oneMKL and oneDNN found by the compiler or by
RERANK_BENCH_FLAGS), the program is built and its --selftest runs on the CPU SYCL device: every way that
builds must answer within its bound of the double reference."""
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "tools" / "measure" / "rerank_gemm_bench.cpp"
TEXT = SRC.read_text(encoding="utf-8")
NOTE = (ROOT / "docs" / "notes" / "translator-choice.md").read_text(encoding="utf-8")


def _matrices() -> list[tuple[str, int, int]]:
    block = TEXT[TEXT.index("const Matrix kMatrices[] = {"):]
    block = block[:block.index("};")]
    return [(n, int(k), int(m)) for n, k, m in re.findall(r'\{\s*"(\w+)",\s*(\d+),\s*(\d+)\s*\}', block)]


def test_the_shapes_are_llama_3_2_1b_and_the_note_s_973_m_weights():
    mats = _matrices()
    assert [m[0] for m in mats] == ["attn_q", "attn_k", "attn_v", "attn_output", "ffn_gate", "ffn_up", "ffn_down"]
    layers = int(re.search(r"constexpr int kLayers = (\d+);", TEXT).group(1))
    total = layers * sum(k * n for _, k, n in mats)
    assert layers == 16 and total == 973_078_528
    assert "973 M weights" in NOTE
    assert all(k % 32 == 0 for _, k, _ in mats)


def test_every_way_the_code_runs_is_documented_in_the_header():
    header = TEXT[:TEXT.index("#include")]
    ran = set(re.findall(r'\{ "(dnn_\w+)", DnnKind::', TEXT))
    ran |= set(re.findall(r'wanted\("(\w+)"\)', TEXT))
    assert ran >= {"mkl_f16", "q8_dequant", "q8_mkl", "dnn_f16_llama", "dnn_f16", "dnn_w8a16", "dnn_w8a16_any",
                   "dnn_w8a8_tok", "dnn_w8a8_g32", "dnn_w8a8_pc"}
    for way in ran:
        assert re.search(rf"^//\s+{way}\s", header, re.MULTILINE), way


def test_the_dequantize_is_the_engine_s_two_values_a_work_item_in_half():
    body = TEXT[TEXT.index("void dequant_q8_0_f16("):]
    body = body[:body.index("\n}\n")]
    assert "constexpr int64_t BS = 256;" in body  # SYCL_DEQUANTIZE_BLOCK_SIZE
    assert "2 * (int64_t) it.get_global_id(0)" in body
    assert "v0 *= d;" in body and "v1 *= d;" in body  # the product in half, as dfloat2 under GGML_SYCL_F16


def test_the_deterministic_switch_is_set_only_where_asked():
    code = "\n".join(line for line in TEXT.splitlines() if not line.lstrip().startswith("//"))
    assert code.count("set_deterministic(true)") == 1
    assert re.search(r"if \(det\) \{\s*attr\.set_deterministic\(true\);", code)


def _flags() -> list[str]:
    extra = os.environ.get("RERANK_BENCH_FLAGS")
    if extra is not None:
        return shlex.split(extra)
    return ["-lmkl_sycl_blas", "-lmkl_intel_ilp64", "-lmkl_sequential", "-lmkl_core", "-ldnnl"]


@pytest.mark.skipif(shutil.which("icpx") is None, reason="no SYCL compiler (icpx) on PATH")
def test_selftest_on_the_cpu_device(tmp_path):
    exe = tmp_path / "rerank_gemm_bench"
    built = subprocess.run(["icpx", "-fsycl", "-O2", "-std=c++17", str(SRC), "-o", str(exe), *_flags()],
                           capture_output=True, text=True, check=False)
    if built.returncode != 0 and ("dnnl" in built.stderr or "mkl" in built.stderr) and "error:" not in built.stderr:
        pytest.skip("oneMKL or oneDNN not found by the linker")
    assert built.returncode == 0, built.stderr[-4000:]
    run = subprocess.run([str(exe), "--device", "cpu", "--selftest"], capture_output=True, text=True, timeout=900,
                         check=False)
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-4000:]
    assert "SELFTEST PASS" in run.stdout
    results = [line.split("\t") for line in run.stdout.splitlines() if line.startswith("RESULT\t")]
    assert {r[1] for r in results} >= {"mkl_f16", "q8_mkl", "dnn_f16", "dnn_w8a16"}
    # the f16 weights are the Q8_0 values: the library GEMM gives the same bytes from either
    by = {(r[1], r[2], r[3], r[4]): r[11] for r in results}
    for (method, det, m, mat), h in by.items():
        if method == "q8_mkl":
            assert by[("mkl_f16", det, m, mat)] == h
