"""v520/engine/0055: a Q8_0 product wider than the 8-bit kernels take goes to oneDNN's matmul on the s8 weights
(weights decompression), in deterministic mode, behind GGML_SYCL_Q8_0_DNN=1 (the operator, 2026-12-12: "2 first then
3"; docs/notes/translator-choice.md, "The engine change: Q8_0 through oneDNN's s8 weights").

Held here: the series is engine-520-speech-vad62 plus one mail under LocalAI's policy carrying one inner patch (1053);
the switch is off by default and is not GGML_SYCL_ENABLE_DNN; the route reads the reordered layout in place, reorders a
weight at its first product, keeps the transposed scales beside the tensor and drops them when the buffer is freed,
reset or parked; it asks oneDNN for its deterministic mode and declines a reference implementation; graphs are not
recorded over it; test-backend-ops gains the widths; nothing private goes upstream; the engine's name."""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
README = " ".join((PATCHES / "v520" / "README.md").read_text(encoding="utf-8").split())
VAD62 = PATCHES / "staged" / "engine-520-speech-vad62.series"
Q8DNN = PATCHES / "staged" / "engine-520-q8-dnn.series"
MAIL = "v520/engine/0055-perf-llama-cpp-Q8_0-past-the-8-bit-kernels-through-o.patch"
INNER = "backend/cpp/llama-cpp/patches/1056-sycl-q8_0-onednn-s8-weights.patch"
NAME = "d98d0d17069f"  # 2026-12-19, the one series: its inner patch renumbered (1053-1057 to 1056-1060), code unchanged; built as 276c6daa661e
PRIVATE = ("Louise", "louise", "München", "Munchen", "Tensor", "sourstar", "VeGa", "vega", "keeper",
           "192.168.", "localai-bugs", "deploy/", "docs/notes", "Claude", "the node", "TrueNAS")


def _lines(series: Path) -> list[str]:
    text = series.read_text(encoding="utf-8")
    return [l for l in text.splitlines() if l and not l.startswith("#")]


def _inner() -> str:
    """The inner patch file the mail adds, as it lands in LocalAI's tree."""
    blocks = [b for b in (PATCHES / MAIL).read_text(encoding="utf-8").split("\ndiff --git ")
              if b.startswith(f"a/{INNER} ") and "\nnew file mode" in b]
    assert len(blocks) == 1
    body = blocks[0].split("\n@@", 1)[1].split("\n", 1)[1]
    return "\n".join(l[1:] for l in body.split("\n") if l.startswith("+"))


def _section(inner: str, path: str) -> str:
    parts = re.split(r"(?m)^(?=diff --git a/)", inner)
    return next(p for p in parts if p.startswith(f"diff --git a/{path} "))


def _added(section: str) -> str:
    return "\n".join(l[1:] for l in section.splitlines() if l.startswith("+") and not l.startswith("+++"))


def test_the_engine_is_the_vad62_engine_plus_one_mail_with_one_inner_patch():
    assert _lines(Q8DNN) == _lines(VAD62) + [MAIL]
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert re.findall(r"(?m)^diff --git a/(\S+) b/", text) == [INNER]
    assert f"diff --git a/{INNER} b/{INNER}\nnew file mode" in text
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(Q8DNN), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == NAME, done.stderr
    assert f"`sycl_f16-{NAME}`" in README and "engine-520-q8-dnn.series" in README


def test_the_mail_is_under_localai_s_policy_and_names_nothing_of_ours():
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    assert "\nFrom: Claude <noreply@anthropic.com>\n" in text
    head = text[:text.index("\n---\n")]
    assert "Assisted-by: Claude Code" in head
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", head, re.MULTILINE | re.IGNORECASE)
    body = text[text.index("\n\n"):].replace("Assisted-by: Claude Code", "")
    for word in PRIVATE:
        assert word not in body, word
    assert _inner().isascii()


def test_the_switch_is_off_by_default_and_is_its_own():
    code = _added(_section(_inner(), "ggml/src/ggml-sycl/ggml-sycl.cpp"))
    assert "int g_ggml_sycl_q8_0_dnn = 0;" in code
    assert 'g_ggml_sycl_q8_0_dnn = ggml_sycl_get_env("GGML_SYCL_Q8_0_DNN", 0);' in code
    assert 'GGML_LOG_INFO("  GGML_SYCL_Q8_0_DNN: %d\\n", g_ggml_sycl_q8_0_dnn);' in code
    # the route is oneDNN's whatever GGML_SYCL_ENABLE_DNN says; the f16 GEMMs keep reading it
    wanted = code[code.index("static bool ggml_sycl_q8_0_dnn_wanted"):code.index("static bool ggml_sycl_op_mul_mat_q8_0_dnn")]
    assert "g_ggml_sycl_enable_dnn" not in wanted
    assert "src0->type == GGML_TYPE_Q8_0" in wanted and "ggml_prec_get_acc(dst) == GGML_PREC_UNDEFINED" in wanted


def test_only_a_mul_mat_of_the_weight_itself_takes_the_route():
    """MUL_MAT_ID's per-expert fallback calls ggml_sycl_mul_mat with copies of the expert tensor (src0_row) that share
    its extra, and dst_row's op is MUL_MAT_ID: such a row must neither reorder one expert's slice under the whole
    tensor's flag nor take another expert's scales (found reading the fallback, 2026-12-12)."""
    code = _added(_section(_inner(), "ggml/src/ggml-sycl/ggml-sycl.cpp"))
    wanted = code[code.index("static bool ggml_sycl_q8_0_dnn_wanted"):code.index("static bool ggml_sycl_op_mul_mat_q8_0_dnn")]
    assert "dst->op == GGML_OP_MUL_MAT" in wanted and "src0->view_src == nullptr" in wanted


def test_no_graph_is_recorded_over_the_route_whatever_onednn_s_version():
    """oneDNN 3.12.3 and later may be recorded (GGML_SYCL_GRAPH_DNNL_SUPPORTED skips mul_mat_uses_onednn), but the
    route allocates a weight's scales and builds its primitive at the weight's first product."""
    code = _added(_section(_inner(), "ggml/src/ggml-sycl/ggml-sycl.cpp"))
    assert "static bool mul_mat_uses_q8_0_dnn(int device, ggml_tensor * dst) {" in code
    check = ("                if (mul_mat_uses_q8_0_dnn(ctx->device, node)) {\n"
             '                    GGML_LOG_DEBUG("%s: disabling SYCL graphs due to %s using GGML_SYCL_Q8_0_DNN\\n", __func__,')
    assert check in code
    inner = _inner()
    # outside the #ifndef GGML_SYCL_GRAPH_DNNL_SUPPORTED that guards oneDNN's own check
    at = inner.index("+                if (mul_mat_uses_q8_0_dnn(ctx->device, node)) {")
    assert inner.index(" #ifndef GGML_SYCL_GRAPH_DNNL_SUPPORTED\n                 if (mul_mat_uses_onednn(", at) > at


def test_the_route_reads_the_reordered_weights_with_their_scales_deterministically():
    code = _added(_section(_inner(), "ggml/src/ggml-sycl/ggml-sycl.cpp"))
    for said in ("mm.wei_md    = dnnl::memory::desc({ K, N }, dt::s8, { 1, K });",
                 "mm.scales_md = dnnl::memory::desc({ G, N }, dt::f16, { N, 1 });",
                 "attr.set_scales(DNNL_ARG_WEIGHTS, (1 << 0) | (1 << 1), { QK8_0, 1 }, dt::f16);",
                 "attr.set_fpmath_mode(dnnl::fpmath_mode::f16, true);",
                 "attr.set_deterministic(true);",
                 'if (impl.find("ref") == std::string::npos) {',
                 "const sycl::half * d = (const sycl::half *) (src0_dd_i + N * K);",
                 "t[g * N + n]    = d[n * G + g];",
                 "args.insert({ DNNL_ARG_WEIGHTS, dnnl::memory(mm.wei_md, eng, const_cast<char *>(src0_dd_i)) });",
                 "if (!extra->optimized_feature.reorder) {"):
        assert said in code, said
    # a weight is reordered at its first product, before the dispatch reads the layout, and before graphs are checked
    assert code.count("opt_for_reorder_q8_0_dnn(") == 3
    assert "if (!split && ggml_sycl_q8_0_dnn_wanted(ctx.device, src0, dst)) {" in code
    # graphs are not recorded over it
    assert "return true;  // GGML_SYCL_Q8_0_DNN" in code
    assert "if (!g_ggml_sycl_enable_dnn && !g_ggml_sycl_q8_0_dnn) {" in code


def test_the_scales_leave_the_device_with_the_buffer():
    inner = _inner()
    sycl = _added(_section(inner, "ggml/src/ggml-sycl/ggml-sycl.cpp"))
    assert "void drop_derived() {" in sycl
    assert sycl.count("drop_derived();") == 3     # freed, reset, parked
    assert "ggml_sycl_free_device(extra->q8_0_dnn_scales, *stream)" in sycl
    common = _added(_section(inner, "ggml/src/ggml-sycl/common.hpp"))
    assert "void * q8_0_dnn_scales = nullptr;" in common
    assert "std::map<std::array<int64_t, 4>, q8_0_dnn_matmul> q8_0_dnn_matmuls;" in common


def test_test_backend_ops_gains_the_widths_and_nothing_else_is_touched():
    inner = _inner()
    assert re.findall(r"(?m)^diff --git a/(\S+) ", inner) == [
        "ggml/src/ggml-sycl/common.hpp", "ggml/src/ggml-sycl/ggml-sycl.cpp", "tests/test-backend-ops.cpp"]
    tests = _added(_section(inner, "tests/test-backend-ops.cpp"))
    assert "for (int n : {81, 128, 268}) {" in tests
    assert "test_mul_mat_reorder_then_big_batch(GGML_TYPE_Q8_0, n)" in tests
    flat = " ".join(inner.split())
    for said in ("GGML_SYCL_Q8_0_DNN=1", "Off by default", "set_deterministic", "The inner patch applies with patch -p1"):
        assert said in flat, said
