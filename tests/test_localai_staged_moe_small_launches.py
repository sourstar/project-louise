"""Staged 0048: the 35B's small decode launches, fewer and shorter (the
operator, 2026-12-05: "C"; docs/notes/qwen4.md, "Would the same levers
speed up the 35B?" and "The 35B's small launches").

Held here: the outer patch is a mail under LocalAI's policy carrying the
inner one only; the inner patch is the ADD chain, CUDA's concat and
the F32/BF16 mat-vec (BF16 added on 2026-12-05, the operator: "Write the
Qwen4 graphs fix and the BF16 mat-vec"), each with its switch or its
decline, and test-backend-ops cases at the models' shapes and the edges;
the candidate is engine-qwen4-hc plus 0048 to 0051 (test_localai_staged_
sycl_graph_execs.py), and its name; the note says what was found and what
is left."""
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0048-llama-cpp-sycl-moe-small-launches.patch"
SERIES = STAGED / "engine-qwen4-launches.series"
BASE = STAGED / "engine-qwen4-hc.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
NAME = "54b5ded537bc"
INNER = "backend/cpp/llama-cpp/patches/0036-sycl-moe-small-launches.patch"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _added(section: str) -> str:
    return "\n".join(l[1:] for l in section.splitlines() if l.startswith("+") and not l.startswith("+++ "))


TEXT = OUTER.read_text(encoding="utf-8")
FILES = _sections(TEXT)
INNER_TEXT = "\n".join(line[1:] for line in FILES[INNER].splitlines()
                       if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
INNER_FILES = _sections(INNER_TEXT)


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == [INNER], "the outer patch carries the inner one only"


def test_the_inner_patch_only_adds_to_the_sycl_backend_and_its_test():
    assert sorted(INNER_FILES) == [
        "ggml/src/ggml-sycl/binbcast.cpp", "ggml/src/ggml-sycl/binbcast.hpp",
        "ggml/src/ggml-sycl/common.hpp", "ggml/src/ggml-sycl/concat.cpp",
        "ggml/src/ggml-sycl/fusion.cpp", "ggml/src/ggml-sycl/fusion.hpp",
        "ggml/src/ggml-sycl/ggml-sycl.cpp", "ggml/src/ggml-sycl/mmvf.cpp", "ggml/src/ggml-sycl/mmvf.hpp",
        "tests/test-backend-ops.cpp",
    ]
    # nothing upstream is removed but the concat, replaced by CUDA's; the local trick that ran SYCL on the OpenCL CPU
    # device is not in it
    for name, section in INNER_FILES.items():
        removed = [l for l in section.splitlines() if l.startswith("-") and not l.startswith("--- ")]
        assert removed == [] or name == "ggml/src/ggml-sycl/concat.cpp", name
    assert "LOCAL-CPU-TEST-HACK" not in INNER_TEXT and "dpct/helper.hpp" not in INNER_TEXT


def test_the_add_chain_sums_in_the_chain_s_order_and_declines_what_it_cannot_do_bytewise():
    kernel = _added(INNER_FILES["ggml/src/ggml-sycl/binbcast.cpp"])
    assert "acc = acc + addends.b[j][ib];" in kernel
    assert "#define GGML_SYCL_MAX_FUSED_ADDS 8" in _added(INNER_FILES["ggml/src/ggml-sycl/binbcast.hpp"])
    fusion = _added(INNER_FILES["ggml/src/ggml-sycl/fusion.cpp"])
    assert "if (!g_ggml_sycl_enable_fusion) {" in fusion
    # CUDA's rule for the chain, a pair left to ADD+ADD, the last ADD left to ADD+RMS_NORM+MUL
    assert "next->src[0] != cgraph->nodes[node_idx + n - 1]" in fusion
    assert "!ggml_are_same_layout(first->src[1], next->src[1])" in fusion
    assert "return 0;  // a pair keeps the ADD+ADD fusion" in fusion
    assert "ggml_sycl_can_fuse(cgraph, node_idx + n - 1, { GGML_OP_ADD, GGML_OP_RMS_NORM, GGML_OP_MUL }, {})" in fusion
    # F32, no broadcast, and an operand may share dst's memory only element for element
    assert "!ggml_are_same_shape(src0, dst)" in fusion and "!ggml_are_same_shape(b, dst)" in fusion
    assert "return t1 <= d0 || d1 <= t0;" in fusion
    sycl = _added(INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"])
    assert "ggml_sycl_op_add_chain_fused(*sycl_ctx, cgraph, i, n_add);" in sycl
    assert "i += n_add - 1;" in sycl


def test_the_concat_is_cuda_s_flat_kernels_with_their_index_maps():
    """The operator, 2026-12-05: "A" - CUDA's concat ported in place of our short-row kernel."""
    section = INNER_FILES["ggml/src/ggml-sycl/concat.cpp"]
    concat = _added(section)
    assert "#33463" in concat and "#33389" in concat and "concat_non_cont_copy_elem" in concat
    # contiguous to dim 3: one flat walk a slice, whatever the row length, every slice in the one launch
    assert concat.count("if (dim != 3 && ggml_is_contiguous_to_3(src0) && ggml_is_contiguous_to_3(src1)) {") == 2
    assert "for (int64_t i3 = item_ct1.get_group(0); i3 < ne3; i3 += item_ct1.get_group_range(0)) {" in concat
    assert "dst_slice[i] = x_slice[row * ne00 + i0];" in concat
    assert "dst_slice[i] = y_slice[row * (ne0 - ne00) + (i0 - ne00)];" in concat
    assert "dst_slice[i] = y_slice[i2 * src1_plane + (i01 - src0_plane)];" in concat
    assert "dst_slice[i] = y_slice[i - src0_size];" in concat
    removed = [l[1:] for l in section.splitlines() if l.startswith("-") and not l.startswith("--- ")]
    assert any("for (int i3 = 0; i3 < dst->ne[3]; i3++) {" in l for l in removed)
    # the whole range within an int, as DPC++ assumes by default
    assert "const int64_t max_groups = INT32_MAX / SYCL_CONCAT_BLOCK_SIZE;" in concat
    # non-contiguous: short rows flat with fast division, longer ones keep the row kernel
    assert "if (ne0 <= SYCL_CONCAT_BLOCK_SIZE / 2 && total > 0 && total <= INT32_MAX) {" in concat
    assert "const sycl::uint2 dm0 = fast_div_modulo(idx, ne0_fd);" in concat
    assert "dm0.y(), dm1.y(), dm2.y(), dm2.x()" in concat
    assert not any("sycl::range<3> gridDim(ne3, ne2, ne1);" in l for l in removed)


def test_the_f32_and_bf16_mat_vec_is_cuda_s_mmvf_tried_before_dmmv_with_a_switch_back():
    mmvf = _added(INNER_FILES["ggml/src/ggml-sycl/mmvf.cpp"])
    assert "sycl::reduce_over_group(item.get_group(), sum, sycl::plus<float>())" in mmvf
    # one column, F32 sums, pair reads: what it cannot read that way goes to its old path
    assert "(src0->type != GGML_TYPE_F32 && src0->type != GGML_TYPE_BF16)" in mmvf
    assert "src0->ne[0] % 2 != 0" in mmvf and "(uintptr_t) src0->data % (2 * ts) != 0" in mmvf
    assert "src0->nb[1] % (2 * ts) != 0" in mmvf and "src1->ne[1] != 1" in mmvf
    # a BF16 pair from one 32-bit word, widened exactly: bf16 is the upper half of an f32
    assert "sycl::bit_cast<float>(w << 16), sycl::bit_cast<float>(w & 0xFFFF0000u)" in mmvf
    assert "mmvf.cu" in _added(INNER_FILES["ggml/src/ggml-sycl/mmvf.hpp"])
    section = INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"]
    sycl = _added(section)
    assert 'ggml_sycl_get_env("GGML_SYCL_DISABLE_MMVF", 0)' in sycl
    # tried before DMMV, so a BF16 column skips DMMV's F16 conversion and half2 sums
    assert re.search(r"\n\+    \} else if \(!split && !g_ggml_sycl_disable_mmvf && "
                     r"ggml_sycl_mul_mat_vec_f_supported\(src0, src1, dst\)\) \{\n(\+[^\n]*\n)+"
                     r" +\} else if \(use_dequantize_mul_mat_vec\) \{", section)
    # the DMMV question the fusions ask and the oneDNN one graphs ask decline what it takes
    assert sycl.count("ggml_sycl_mul_mat_vec_f_supported(src0, src1, dst)) {") == 3
    assert "return false;  // the F32/BF16 mat-vec, which ggml_sycl_mul_mat() tries before DMMV" in sycl


def test_test_backend_ops_holds_the_model_s_shapes_and_the_edges():
    tests = _added(INNER_FILES["tests/test-backend-ops.cpp"])
    assert "struct test_add_chain_rms_norm_mul : public test_case {" in tests
    assert "for (int nf : { 3, 7, 8, 9, 10 }) {" in tests
    assert "for (int64_t k : { 4, 8, 9, 10 }) {" in tests and "new test_moe_reduce(2048, k, 1)" in tests
    assert "new test_concat(type, {3, 8192, 1, 1}, 1, 0, 16)" in tests
    assert "new test_concat(type, {3, 8192, 1, 1}, 7, 0, 16)" in tests
    # the flat kernels' limits, and upstream's cases for them (#33463, #33389)
    assert "for (int64_t ne0_b : { 63, 64, 65 }) {" in tests
    assert "new test_concat(GGML_TYPE_F32, {4, 2, 1, 70000}, 2, 2, 0)" in tests
    assert "new test_concat(GGML_TYPE_Q8_0, {512, 1, 2, 1024}, 5, 2, 0)" in tests
    assert "new test_concat(GGML_TYPE_F32, {3, 8192, 4, 1}, 1, 0, 1)" in tests
    assert "{1, 2048}, {32, 2048}, {256, 2048}" in tests and "{5, 129}" in tests
    # the perf list at the 35B's decode shapes
    assert "new test_moe_reduce(2048, 8, 1)" in tests
    assert "new test_mul_mat(GGML_TYPE_F32, GGML_TYPE_F32, m, 1, 2048, {1, 1}, {1, 1})" in tests
    # BF16: Qwen4's indexer and output hc, a k DMMV could not take, the declines
    assert "{128, 2048}, {2048, 2048}, {256, 8192}, {8192, 256}" in tests and "{3, 66}" in tests
    assert "{0, 1, 2, 3}, 2051));" in tests and "1, false, 0, 0, sizeof(ggml_bf16_t)));" in tests
    assert "// Qwen4's BF16 mat-vecs at decode" in tests


def test_the_candidate_is_engine_qwen4_hc_plus_0048_to_0052_and_its_name_is_held():
    lines = lambda p: [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    assert lines(SERIES) == lines(BASE) + ["staged/" + OUTER.name,
                                           "staged/0049-llama-cpp-sycl-graph-execs-per-topology.patch",
                                           "staged/0050-llama-cpp-sycl-q8-1-block-sum.patch",
                                           "staged/0051-llama-cpp-sycl-bin-bcast-types.patch",
                                           "staged/0052-llama-cpp-sycl-graph-updatable-copies.patch"]
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                          check=False, env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == NAME


@pytest.mark.parametrize("said", [
    NAME, "The 35B's small launches", "GGML_SYCL_DISABLE_MMVF=1", "GGML_SYCL_ENABLE_FUSION=0",
    "ADD_CHAIN_RMS_NORM_MUL", "MOE_REDUCE", "not oneMKL's or DMMV's bytes", "113 → ~123 t/s",
    # the operator's "A" on SYCL graphs for the 35B: checked in this pass, then on if clean
    'the operator, 2026-12-05: "A"', "a park and unpark under graphs",
    # BF16 folded in before any card had built 8967ead52d0d
    "takes BF16 weights too", "was never built for a card",
    # the concat: CUDA's, the operator's "A"
    "The concat, CUDA's", "same, since the port",
])
def test_the_note_says_what_the_patch_does_and_what_is_left(said):
    assert said in NOTE, said
