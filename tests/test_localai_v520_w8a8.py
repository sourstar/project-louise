"""v520/engine/0057: an F16 weight's product wider than one column goes to oneDNN's s8 x s8 matmul (weights in s8
with one scale a row, made from the f16 bytes at the weight's first product; activations in s8 with one scale a token),
in deterministic mode, behind GGML_SYCL_W8A8 (the operator, 2026-12-13: "Test a full 8bit reranker";
docs/notes/translator-choice.md, "A full 8-bit reranker").

Held here: the series is engine-520-q8-dnn plus one mail under LocalAI's policy carrying one inner patch (1055); the
switch is off by default, its own, and 2 leaves ffn_down in f16; the weight's copy and scales are made as stated and
dropped with the buffer; oneDNN is asked for its deterministic mode with per-token and per-row scales, and a reference
implementation is declined; graphs are not recorded over it; test-backend-ops gains the shapes; nothing private goes
upstream; the engine's name."""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
README = " ".join((PATCHES / "v520" / "README.md").read_text(encoding="utf-8").split())
Q8DNN = PATCHES / "staged" / "engine-520-q8-dnn.series"
W8A8 = PATCHES / "staged" / "engine-520-w8a8.series"
MAIL = "v520/engine/0057-perf-llama-cpp-F16-weights-as-s8-x-s8-through-oneDNN.patch"
INNER = "backend/cpp/llama-cpp/patches/1058-sycl-w8a8-onednn.patch"
NAME = "7c0cf18bfc22"  # 2026-12-19, the one series: its inner patch renumbered (1053-1057 to 1056-1060), code unchanged; built as 17443616ab5e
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


def _code() -> str:
    return _added(_section(_inner(), "ggml/src/ggml-sycl/ggml-sycl.cpp"))


def _between(code: str, start: str, end: str) -> str:
    return code[code.index(start):code.index(end, code.index(start))]


def test_the_engine_is_the_q8_dnn_engine_plus_one_mail_with_one_inner_patch():
    assert _lines(W8A8) == _lines(Q8DNN) + [MAIL]
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert re.findall(r"(?m)^diff --git a/(\S+) b/", text) == [INNER]
    assert f"diff --git a/{INNER} b/{INNER}\nnew file mode" in text
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(W8A8), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == NAME, done.stderr
    assert f"`sycl_f16-{NAME}`" in README and "engine-520-w8a8.series" in README


def test_the_mail_is_under_localai_s_policy_and_names_nothing_of_ours():
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert text.startswith("From 0000000000000000000000000000000000000000 ")
    assert "\nFrom: Claude <noreply@anthropic.com>\n" in text
    head = text[:text.index("\n---\n")]
    assert "Assisted-by: Claude Code" in head
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", head, re.MULTILINE | re.IGNORECASE)
    # our own words: the message, the inner patch's description and the lines it adds (its context lines are
    # llama.cpp's and earlier patches')
    inner = _inner()
    ours = (head[head.index("\n\n"):].replace("Assisted-by: Claude Code", "") + inner[:inner.index("\n---\n")]
            + "".join(_added(_section(inner, p)) for p in re.findall(r"(?m)^diff --git a/(\S+) ", inner)))
    for word in PRIVATE:
        assert word not in ours, word
    assert inner.isascii()


def test_the_switch_is_off_by_default_its_own_and_2_leaves_ffn_down_in_f16():
    code = _code()
    assert "int g_ggml_sycl_w8a8 = 0;" in code
    assert 'g_ggml_sycl_w8a8 = std::clamp(ggml_sycl_get_env("GGML_SYCL_W8A8", 0), 0, 2);' in code
    assert 'GGML_LOG_INFO("  GGML_SYCL_W8A8: %d\\n", g_ggml_sycl_w8a8);' in code
    wanted = _between(code, "static bool ggml_sycl_w8a8_wanted", "static bool ggml_sycl_op_mul_mat_w8a8")
    assert "g_ggml_sycl_enable_dnn" not in wanted and "g_ggml_sycl_q8_0_dnn" not in wanted
    for said in ("g_ggml_sycl_w8a8 != 0", "dst->op == GGML_OP_MUL_MAT", "src0->type == GGML_TYPE_F16",
                 "src0->view_src == nullptr", "src0->extra != nullptr", "src1->type == GGML_TYPE_F32",
                 "ggml_prec_get_acc(dst) == GGML_PREC_UNDEFINED", "ggml_sycl_src1_f16_ok(dst)",
                 '(g_ggml_sycl_w8a8 != 2 || strstr(src0->name, "ffn_down") == nullptr)'):
        assert said in wanted, said
    # an F16 tensor has an extra only under the switch, and only outside a compute buffer: off, nothing changes
    assert ("if (g_ggml_sycl_w8a8 && tensor->type == GGML_TYPE_F16 && tensor->extra == nullptr &&\n"
            "        ggml_backend_buffer_get_usage(buffer) != GGML_BACKEND_BUFFER_USAGE_COMPUTE) {") in code


def test_the_weight_and_the_activations_are_quantized_as_stated():
    op = _between(_code(), "static bool ggml_sycl_op_mul_mat_w8a8", "static bool mul_mat_uses_w8a8")
    # the weight, once: one f16 scale a row, d = max|w| / 127 rounded to f16, q = round(w / d)
    for said in ("if (extra->w8a8_weights == nullptr) {",
                 "const sycl::half dh = (sycl::half) (amax / 127.0f);",
                 "q[n * K + k] = (int8_t) sycl::clamp(sycl::round((float) w[n * K + k] * id), -127.0f, 127.0f);",
                 "extra->w8a8_weights = q;",
                 # the activations, every product: one f32 scale a token
                 "const float s  = amax / 127.0f;",
                 "xq[m * K + k] = (int8_t) sycl::clamp(sycl::round(x[m * K + k] * is), -127.0f, 127.0f);"):
        assert said in op, said
    # a maximum over a work-group is exact in any order
    assert op.count("sycl::reduce_over_group(item.get_group(), amax, sycl::maximum<float>())") == 2


def test_onednn_is_asked_for_s8_x_s8_with_the_two_scales_deterministically():
    op = _between(_code(), "static bool ggml_sycl_op_mul_mat_w8a8", "static bool mul_mat_uses_w8a8")
    for said in ("mm.src_md        = dnnl::memory::desc({ M, K }, dt::s8, { K, 1 });",
                 "mm.wei_md        = dnnl::memory::desc({ K, N }, dt::s8, { 1, K });",
                 "mm.scales_md     = dnnl::memory::desc({ N }, dt::f16, { 1 });",
                 "mm.src_scales_md = dnnl::memory::desc({ M, 1 }, dt::f32, { 1, 1 });",
                 "attr.set_scales(DNNL_ARG_SRC, (1 << 0) | (1 << 1), { 1, K }, dt::f32);",
                 "attr.set_scales(DNNL_ARG_WEIGHTS, 1 << 1, {}, dt::f16);",
                 "attr.set_deterministic(true);",
                 'if (impl.find("ref") == std::string::npos) {',
                 "args.insert({ DNNL_ARG_ATTR_SCALES | DNNL_ARG_SRC, dnnl::memory(mm.src_scales_md, eng, x_s.get()) });"):
        assert said in op, said
    assert "set_fpmath_mode" not in op
    # its own primitives, not Q8_0's: a shape can be both
    assert "ctx.w8a8_matmuls.find(key)" in op and "q8_0_dnn_matmuls" not in op
    # taken in op_mul_mat_sycl only for the whole matrix, and the f16 route answers when it declines
    assert ("    if (row_diff == src0->ne[1] && ggml_sycl_w8a8_wanted(src0, src1, dst) &&\n"
            "        ggml_sycl_op_mul_mat_w8a8(ctx, src0, src0_dd_i, src1_ddf_i, dst_dd_i, row_diff, src1_ncols, ldc, stream)) {\n"
            "        return;\n    }") in _code()


def test_no_graph_is_recorded_over_the_route_whatever_onednn_s_version():
    code = _code()
    assert "static bool mul_mat_uses_w8a8(ggml_tensor * dst) {" in code
    inner = _inner()
    at = inner.index("+                if (mul_mat_uses_w8a8(node)) {")
    assert inner.index(" #ifndef GGML_SYCL_GRAPH_DNNL_SUPPORTED\n                 if (mul_mat_uses_onednn(", at) > at


def test_the_copy_leaves_the_device_with_the_buffer():
    inner = _inner()
    code = _added(_section(inner, "ggml/src/ggml-sycl/ggml-sycl.cpp"))
    assert "ggml_sycl_free_device(extra->w8a8_weights, *stream)" in code
    # inside drop_derived(), which the free, the reset and the park call (1053), after 1053's own scales
    assert ("                 extra->q8_0_dnn_scales = nullptr;\n"
            "             }\n"
            "+            if (extra->w8a8_weights != nullptr) {\n") in inner
    assert inner.index(" void drop_derived() {") < inner.index("+            if (extra->w8a8_weights != nullptr) {")
    common = _added(_section(inner, "ggml/src/ggml-sycl/common.hpp"))
    assert "void * w8a8_weights = nullptr;" in common and "void * w8a8_scales  = nullptr;" in common
    assert "std::map<std::array<int64_t, 4>, q8_0_dnn_matmul> w8a8_matmuls;" in common


def test_test_backend_ops_gains_the_shapes_and_nothing_else_is_touched():
    inner = _inner()
    assert re.findall(r"(?m)^diff --git a/(\S+) ", inner) == [
        "ggml/src/ggml-sycl/common.hpp", "ggml/src/ggml-sycl/ggml-sycl.cpp", "tests/test-backend-ops.cpp"]
    tests = _added(_section(inner, "tests/test-backend-ops.cpp"))
    assert "for (int n : {2, 81, 268}) {" in tests
    assert "test_mul_mat(GGML_TYPE_F16, GGML_TYPE_F32, 512, 268, 2048, {1, 1}, {1, 1})" in tests
    assert "test_mul_mat(GGML_TYPE_F16, GGML_TYPE_F32, 256, 76, 8192, {1, 1}, {1, 1})" in tests
    flat = " ".join(inner.split())
    for said in ("GGML_SYCL_W8A8=1", "GGML_SYCL_W8A8=2", "Off by default", "set_deterministic",
                 "The inner patch applies with patch -p1 after 1056."):
        assert said in flat, said
