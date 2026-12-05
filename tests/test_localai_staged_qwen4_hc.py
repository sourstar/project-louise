"""Staged 0047: SYCL fuses Qwen4's hyper-connection small ops, four
launches fewer in each of its 80 sublayers (docs/notes/qwen4.md, "Why
Qwen4 is slower": 2,316 launches a decoded token against the 35B's 1,469).

Held here: the outer patch is a mail under LocalAI's policy carrying the
inner one only; the inner patch is the two fusions, the DMMV decision they
share with the unfused mul-mat, the allocation the post gate needs, and
test-backend-ops cases of the model's own sublayer; the candidate is
engine-qwen4-fa plus 0047, and its name; the note says what was found."""
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0047-llama-cpp-sycl-qwen4-hc-fusions.patch"
SERIES = STAGED / "engine-qwen4-hc.series"
BASE = STAGED / "engine-qwen4-fa.series"
BUILD = ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
NAME = "10308a786ff6"
INNER = "backend/cpp/llama-cpp/patches/0035-sycl-qwen4-hc-fusions.patch"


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


def test_the_inner_patch_touches_the_sycl_backend_and_its_test_only():
    assert sorted(INNER_FILES) == [
        "ggml/src/ggml-sycl/dmmv.cpp", "ggml/src/ggml-sycl/dmmv.hpp",
        "ggml/src/ggml-sycl/dsv4-hc.cpp", "ggml/src/ggml-sycl/dsv4-hc.hpp",
        "ggml/src/ggml-sycl/fusion.cpp", "ggml/src/ggml-sycl/ggml-sycl.cpp",
        "tests/test-backend-ops.cpp",
    ]
    # the local trick that ran the SYCL backend on the OpenCL CPU device is not in it
    assert "LOCAL-CPU-TEST-HACK" not in INNER_TEXT and "dpct/helper.hpp" not in INNER_TEXT


def test_the_mul_mat_keeps_its_dmmv_decision_and_the_fusion_asks_the_same_question():
    sycl = INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"]
    removed = [l[1:].strip() for l in sycl.splitlines() if l.startswith("-") and not l.startswith("--- ")]
    added = _added(sycl)
    # the decision moves, it does not change: every removed line comes back inside the helper
    moved = [l for l in removed if l]
    for line in moved:
        assert line in added, line
    assert "const bool use_dequantize_mul_mat_vec = ggml_sycl_mul_mat_use_dmmv(ctx, src0, src1, dst);" in added
    assert "!ggml_sycl_mul_mat_use_dmmv(ctx, w, y, mm)" in added
    # where the fusion declines, the unfused nodes run: a decline returns 0
    body = added[added.index("static int ggml_sycl_mul_mat_scale_fused("):]
    body = body[:body.index("#endif // GGML_SYCL_DMMV_HAS_ESIMD")]
    assert body.count("return 0;") >= 5


def test_the_mul_mat_scale_kernel_is_the_unfused_row_pair_kernel_with_its_store_changed():
    dmmv = _added(INNER_FILES["ggml/src/ggml-sycl/dmmv.cpp"])
    assert "struct esimd_dmmv_row_pair_scale_policy {" in dmmv
    # the same rows per work-group as the plain policy, the same launch: the dot products do not change
    assert "ESIMD_INLINE int  row_a(int g) const { return g * 2; }" in dmmv
    assert "q8_0_esimd_launch_scaled(esimd_dmmv_row_pair_scale_policy{" in dmmv
    assert "(nrows + 1) / 2, stream);" in dmmv
    # the SCALE kernel's expression, and the SiLU only on the leading rows it was asked for
    assert "const float v = scale * sum + bias;" in dmmv
    assert "if (silu_dst != nullptr && row < n_silu) {" in dmmv


def test_the_post_gate_is_computed_as_the_unfused_kernels_compute_it():
    hc = _added(INNER_FILES["ggml/src/ggml-sycl/dsv4-hc.cpp"])
    assert "const float sig = 1.0f / (1.0f + op_exp(-(gate_scale_in * p)));" in hc  # op_sigmoid's expression
    assert "p = gate_scale_out * sig;" in hc
    fusion = _added(INNER_FILES["ggml/src/ggml-sycl/fusion.cpp"])
    # biases are not folded, the chain feeds only the post weights, hc_post is the only output
    assert "ggml_can_fuse_subgraph(cgraph, node_idx, ops, { node_idx + n - 1 })" in fusion
    assert "ggml_get_op_params_f32(scale_out, 1) != 0.0f" in fusion
    assert "hc_post->src[2] != scale_out" in fusion


def test_the_gate_input_stays_allocated_until_the_hc_post_reads_it():
    sycl = _added(INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"])
    assert "static ggml_tensor * ggml_sycl_hc_post_gate_input(const ggml_tensor * hc_post) {" in sycl
    assert ("params->add_alloc_dep(params->user_data, in->view_src ? in->view_src : in, cgraph->nodes[i]);"
            in sycl)
    # the 3-op form never reads a scale's output, which nothing keeps allocated
    fusion = _added(INNER_FILES["ggml/src/ggml-sycl/fusion.cpp"])
    assert "if (!scale_in && sigmoid->src[0]->op == GGML_OP_SCALE) {" in fusion


def test_test_backend_ops_holds_the_model_s_own_sublayer():
    tests = _added(INNER_FILES["tests/test-backend-ops.cpp"])
    assert "struct test_qwen4_hc_sublayer : public test_case {" in tests
    assert "bool run_whole_graph() override { return true; }" in tests
    # the fused and the declined paths, decode and a prompt batch, Qwen4-35B-A3B's shape
    assert "for (bool merged : {true, false}) {" in tests and "for (int64_t n_tokens : {1, 7}) {" in tests
    assert "new test_qwen4_hc_sublayer(GGML_TYPE_Q8_0, 2048, 256, n_tokens, merged)" in tests
    assert "new test_qwen4_hc_sublayer(GGML_TYPE_Q4_0, 64, 32, n_tokens, merged)" in tests
    assert "new test_qwen4_hc_sublayer(GGML_TYPE_Q8_0, 2048, 256, 1, true)" in tests


def test_the_candidate_is_engine_qwen4_fa_plus_0047_and_its_name_is_held():
    lines = lambda p: [l.strip() for l in p.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    assert lines(SERIES) == lines(BASE) + ["staged/" + OUTER.name]
    done = subprocess.run(["sh", str(BUILD), "sycl_f16", "/nonexistent"], capture_output=True, text=True,
                          check=False, env=dict(os.environ, SERIES_FILE=str(SERIES), NAME_ONLY="1"), cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == NAME


@pytest.mark.parametrize("said", [
    NAME, "HC_POST_GATE", "QWEN4_HC_SUBLAYER", "GGML_SYCL_ENABLE_FUSION=0", "320 launches",
    "The mat-vec retune is dropped.",
    # the 35B's evaluation (the operator, 2026-12-05): the levers that apply to it, upstream's where it has one
    "Qwen4's own levers do not apply.", "`n_fuse`", "`multi_add`", "`mmvf`", "`concat_T_sycl`", "The copies are load time.",
])
def test_the_note_says_what_the_patch_does_and_what_is_left(said):
    assert said in NOTE, said
