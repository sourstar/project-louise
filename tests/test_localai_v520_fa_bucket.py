"""v520/engine/0058: the oneDNN flash-attention path runs on query rows padded up to a bucket, so one compiled SDPA
partition serves every query length in it, behind GGML_SYCL_FA_ONEDNN_BUCKET (#87, the operator, 2026-12-13: "I agree
f16 plus fused attention", "Measure first"; docs/notes/translator-choice.md, "The reranker's choice: f16 plus fused
attention").

Held here: the series is the live engine-520-speech-vad62 plus one mail under LocalAI's policy carrying one inner patch
(1056); the switch is off by default and its own; the padding is as stated (zero Q rows, zero mask rows, a mask copy
only when padded, the partition compiled for the padded length, the padding's output rows not read); the op's
reservation grows with it; nothing private goes upstream; the engine's name."""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / "deploy" / "localai" / "patches"
README = " ".join((PATCHES / "v520" / "README.md").read_text(encoding="utf-8").split())
LIVE = PATCHES / "staged" / "engine-520-speech-vad62.series"
BUCKET = PATCHES / "staged" / "engine-520-fa-bucket.series"
MAIL = "v520/engine/0058-perf-llama-cpp-oneDNN-attention-compiled-per-bucket.patch"
INNER = "backend/cpp/llama-cpp/patches/1059-sycl-fa-onednn-bucket.patch"
NAME = "b00ee13ac49d"  # 2026-12-19, the one series: its inner patch renumbered (1053-1057 to 1056-1060), code unchanged; built as ff7e15f1e2d0
PRIVATE = ("Louise", "louise", "München", "Munchen", "Tensor", "sourstar", "VeGa", "vega", "keeper",
           "192.168.", "localai-bugs", "deploy/", "docs/notes", "Claude", "the node", "TrueNAS")
ONEDNN = "ggml/src/ggml-sycl/fattn-onednn.cpp"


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


def test_the_engine_is_the_live_engine_plus_one_mail_with_one_inner_patch():
    assert _lines(BUCKET) == _lines(LIVE) + [MAIL]
    text = (PATCHES / MAIL).read_text(encoding="utf-8")
    assert re.findall(r"(?m)^diff --git a/(\S+) b/", text) == [INNER]
    assert f"diff --git a/{INNER} b/{INNER}\nnew file mode" in text
    done = subprocess.run(["sh", str(ROOT / "deploy" / "localai" / "llama-cpp" / "build.sh"), "sycl_f16", "/nonexistent"],
                          capture_output=True, text=True, check=False,
                          env=dict(os.environ, SERIES_FILE=str(BUCKET), NAME_ONLY="1"), cwd=ROOT)
    assert done.stdout.strip() == NAME, done.stderr
    assert f"`sycl_f16-{NAME}`" in README and "engine-520-fa-bucket.series" in README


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


def test_the_switch_is_off_by_default_and_its_own():
    inner = _inner()
    code = _added(_section(inner, "ggml/src/ggml-sycl/ggml-sycl.cpp"))
    assert "int g_ggml_sycl_fa_onednn_bucket = 0;" in code
    assert ('g_ggml_sycl_fa_onednn_bucket = std::max(ggml_sycl_get_env("GGML_SYCL_FA_ONEDNN_BUCKET", 0), 0);'
            in code)
    assert 'GGML_LOG_INFO("  GGML_SYCL_FA_ONEDNN_BUCKET: %d\\n", g_ggml_sycl_fa_onednn_bucket);' in code
    assert "extern int g_ggml_sycl_fa_onednn_bucket;" in _added(_section(inner, "ggml/src/ggml-sycl/common.hpp"))
    # 0 or 1: the exact length, as before
    rows = _added(_section(inner, ONEDNN))
    assert ("int64_t ggml_sycl_fattn_onednn_rows(int64_t q) {\n"
            "    const int64_t b = g_ggml_sycl_fa_onednn_bucket;\n"
            "    return b > 1 ? (q + b - 1) / b * b : q;\n}") in rows


def test_the_padding_is_zeros_computed_apart_and_dropped():
    inner = _inner()
    code = _added(_section(inner, ONEDNN))
    for said in (
            # Q: the padding's rows zeros, the real rows at their place in qb rows
            "const int64_t qb = ggml_sycl_fattn_onednn_rows(q);",
            "Qf_pool.emplace(ctx.pool(), (size_t) H * qb * d);",
            "    if (qb != q) {\n        stream->memset(Qf_ptr, 0, (size_t) H * qb * d * sizeof(sycl::half));\n    }",
            "Q->nb[1], Q->nb[2], Q->nb[3], stream, qb);",
            "dst[i0 + ne0 * (i1 + r * (i2 + ne2 * i3))] = (sycl::half) (*p);",
            # the mask: copied only when padded, its q rows as the SDPA read them before, the padding's rows zeros
            "if (mask && qb != q) {",
            "stream->memcpy(mp, mask->data, (size_t) q * seq * sizeof(sycl::half));",
            "stream->memset(mp + q * seq, 0, (size_t) (qb - q) * seq * sizeof(sycl::half));",
            "if (E.has_mask && r == E.id_mask) return mask_ptr;",
            # the partition: compiled for qb, keyed on qb
            "(long long) H, (long long) Hkv, (long long) qb, (long long) seq,",
            "build_sdpa(eng, (int) H, (int) Hkv, (int) qb, (int) seq, (int) d, has_mask, k_str, v_str)",
            # the output: qb rows, the padding's not read
            "outf_pool.emplace(ctx.pool(), (size_t) H * qb * d);",
            "permute_sdpa_out_sycl(outf_ptr, (float *) dst->data, mb, H, q, qb, d, stream);",
            "= (float) out[e + d * (t + qb * (h + H * b))];"):
        assert said in code, said
    # without the switch, K and V staging keep their layout: the destination's rows default to the source's
    assert "const int64_t r = dne1 > 0 ? dne1 : ne1;" in code


def test_the_reservation_grows_with_the_padding():
    inner = _inner()
    sizing = _added(_section(inner, "ggml/src/ggml-sycl/fattn.cpp"))
    for said in ("const int64_t qb = ggml_sycl_fattn_onednn_rows(q);",
                 "need_Q     = (size_t) H * qb * d;", "need_out   = (size_t) H * qb * d;",
                 "if (qb != q && dst->src[3]) {\n            need_mask = (size_t) qb * K->ne[1];",
                 "extra.mask_buffer_ptr  = ggml_sycl_fattn_reserve_halves(extra, need_mask);"):
        assert said in sizing, said
    assert "uintptr_t mask_buffer_ptr  = 0;" in _added(_section(inner, "ggml/src/ggml-sycl/fattn.hpp"))


def test_nothing_else_is_touched_and_the_description_says_what_it_does():
    inner = _inner()
    assert re.findall(r"(?m)^diff --git a/(\S+) ", inner) == [
        "ggml/src/ggml-sycl/common.hpp", ONEDNN, "ggml/src/ggml-sycl/fattn-onednn.hpp",
        "ggml/src/ggml-sycl/fattn.cpp", "ggml/src/ggml-sycl/fattn.hpp", "ggml/src/ggml-sycl/ggml-sycl.cpp"]
    flat = " ".join(inner.split())
    for said in ("GGML_SYCL_FA_ONEDNN_BUCKET=N", "Off by default (0)",
                 "The inner patch applies with patch -p1 after 1058"):
        assert said in flat, said
