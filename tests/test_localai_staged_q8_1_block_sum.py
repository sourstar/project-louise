"""Staged 0050: SYCL's q8_1 block sum is that of the rounded values, as the
CPU's q8_1 (docs/notes/qwen4.md, "The q8_1 block sum").

Candidate a0e316bb4c8f's card pass stopped at test-backend-ops'
DSV4_HC_POST q4_0 chain (ERR 5.27e-4 > 5e-4). München's 210 runs: 16
failures, the same rate before 0047 and 0048; the two q4_0 mul-mats take
MMVQ's q8_1. Upstream's quantizer stores the sum of the unrounded inputs,
so q4_0's offset term and its dot product read different activations.
Held here: the outer patch is a mail under LocalAI's policy carrying the
inner one only; the inner patch touches the quantizers, the switch and
the test only; the sum is the rounded values' times d (ggml-quants.c's
definition), both quantizers take it, upstream's stays behind
GGML_SYCL_Q8_1_INPUT_SUM=1; flash attention's quantizer takes it too,
unconditionally, as CUDA's open PR #33425 does, with its test; the series
and the note."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
STAGED = ROOT / "deploy" / "localai" / "patches" / "staged"
OUTER = STAGED / "0050-llama-cpp-sycl-q8-1-block-sum.patch"
SERIES = STAGED / "engine-qwen4-launches.series"
NOTE = " ".join((ROOT / "docs" / "notes" / "qwen4.md").read_text(encoding="utf-8").split())
INNER = "backend/cpp/llama-cpp/patches/0038-sycl-q8-1-block-sum.patch"


def _sections(patch: str) -> dict[str, str]:
    parts = re.split(r"(?m)^(?=diff --git a/)", patch[patch.index("\n---\n"):])
    return {re.match(r"diff --git a/(\S+)", p).group(1): p for p in parts if p.startswith("diff --git")}


def _lines(section: str, sign: str) -> str:
    skip = sign * 3 + " "
    return "\n".join(l[1:] for l in section.splitlines() if l.startswith(sign) and not l.startswith(skip))


TEXT = OUTER.read_text(encoding="utf-8")
FILES = _sections(TEXT)
INNER_TEXT = "\n".join(line[1:] for line in FILES[INNER].splitlines()
                       if line.startswith("+") and not line.startswith("+++ b/backend/")) + "\n"
INNER_FILES = _sections(INNER_TEXT)
QUANT = INNER_FILES["ggml/src/ggml-sycl/quantize.hpp"]
FATTN = _lines(INNER_FILES["ggml/src/ggml-sycl/fattn-common.hpp"], "+")
TESTS = _lines(INNER_FILES["tests/test-backend-ops.cpp"], "+")
SYCL = _lines(INNER_FILES["ggml/src/ggml-sycl/ggml-sycl.cpp"], "+")


def test_it_is_a_mail_under_localai_s_policy():
    assert TEXT.startswith("From 0000000000000000000000000000000000000000 ")
    message = TEXT[:TEXT.index("\n---\n")]
    assert re.search(r"^Assisted-by: ", message, re.MULTILINE)
    assert not re.search(r"^(Signed-off-by|Co-Authored-By):", message, re.MULTILINE | re.IGNORECASE)
    assert sorted(FILES) == [INNER], "the outer patch carries the inner one only"
    assert "(patches/0038-sycl-q8-1-block-sum.patch), after 0037." in message


def test_the_inner_patch_touches_the_quantizers_their_switch_and_the_test_only():
    assert sorted(INNER_FILES) == ["ggml/src/ggml-sycl/fattn-common.hpp", "ggml/src/ggml-sycl/ggml-sycl.cpp",
                                   "ggml/src/ggml-sycl/quantize.hpp", "tests/test-backend-ops.cpp"]
    for name in ("ggml/src/ggml-sycl/ggml-sycl.cpp", "ggml/src/ggml-sycl/fattn-common.hpp",
                 "tests/test-backend-ops.cpp"):
        assert _lines(INNER_FILES[name], "-") == "", name
    # the local trick that ran SYCL on the OpenCL CPU device (in dpct/helper.hpp, not a file of the patch) is not in it
    assert "LOCAL-CPU-TEST-HACK" not in INNER_TEXT


def test_flash_attention_s_quantizer_takes_the_rounded_sum_as_cuda_s_open_fix_with_its_test():
    # ggml-org/llama.cpp PR #33425 (issue #33418), ported: unconditional, no switch reaches device code
    assert "PR #33425" in FATTN and "#33418" in FATTN
    assert "for (int l = 0; l < int(sizeof(int)); ++l) {\n        sum_q += q8[l];\n    }" in FATTN
    assert "sum_q += dpct::permute_sub_group_by_xor(" in FATTN
    assert "sum = d * sum_q;" in FATTN and "g_ggml_sycl_q8_1_input_sum" not in FATTN
    # whole = the context and the additions: the sum is taken after the rounding, before it is stored
    whole = "\n".join(l[1:] for l in INNER_FILES["ggml/src/ggml-sycl/fattn-common.hpp"].splitlines()
                      if l[:1] in " +" and not l.startswith("+++ "))
    assert whole.index("sum = d * sum_q;") < whole.index("yq32[")
    assert "struct test_flash_attn_ext_q_sum : public test_flash_attn_ext {" in TESTS
    assert "GGML_TYPE_Q8_0, GGML_TYPE_Q4_0, GGML_TYPE_Q4_1, GGML_TYPE_Q5_0, GGML_TYPE_Q5_1" in TESTS


def test_the_sum_is_d_times_that_of_the_rounded_values():
    added = _lines(QUANT, "+")
    assert "qsum += quantized_values[i];" in added
    assert "sum = sycl::reduce_over_group(it.get_sub_group(), qsum, sycl::plus<int>()) * d;" in added
    # taken after the rounding and after d is set to 0 for an all-zero block
    whole = "\n".join(l[1:] for l in QUANT.splitlines() if l[:1] in " +" and not l.startswith("+++ "))
    assert whole.index("d = amax == 0 ? 0 : d;") < whole.index("qsum += quantized_values[i];")
    assert "quantize_row_q8_1_ref: s = sum(q) * d" in added
    # the change is upstream CUDA's, ported: named in the code, not claimed as CUDA's opposite
    assert "ggml-org/llama.cpp#31247" in added and "Upstream (and CUDA)" not in added


def test_both_quantizers_take_it_and_upstream_s_sum_stays_behind_the_switch():
    added = _lines(QUANT, "+")
    assert added.count("quantize_q8_1_impl<ElementsPerWI>(x, quantized_values, d, sum, input_sum, it);") == 2
    assert "if (input_sum) {\n        sum = sycl::reduce_over_group(it.get_sub_group(), sum, sycl::plus<float>());" in added
    assert "const bool input_sum = g_ggml_sycl_q8_1_input_sum != 0;" in added
    assert "quantize_f<QK8_1 / WARP_SIZE>()(x, vy, kx, kx_padded, input_sum, it);" in added
    assert "void operator()(const float *, void *, int, int, bool, const sycl::nd_item<1> &) const {}" in added
    assert "extern int g_ggml_sycl_q8_1_input_sum;" in added


def test_the_switch_its_default_and_its_report():
    assert "int g_ggml_sycl_q8_1_input_sum = 0;" in SYCL
    assert 'g_ggml_sycl_q8_1_input_sum = ggml_sycl_get_env("GGML_SYCL_Q8_1_INPUT_SUM", 0);' in SYCL
    assert 'GGML_LOG_INFO("  GGML_SYCL_Q8_1_INPUT_SUM: %d\\n", g_ggml_sycl_q8_1_input_sum);' in SYCL


def test_the_series_carries_it_after_0049():
    lines = [l.strip() for l in SERIES.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    at = lines.index("staged/" + OUTER.name)
    assert lines[at - 2:at] == ["staged/0048-llama-cpp-sycl-moe-small-launches.patch",
                                "staged/0049-llama-cpp-sycl-graph-execs-per-topology.patch"]


@pytest.mark.parametrize("said", [
    "The q8_1 block sum", "GGML_SYCL_Q8_1_INPUT_SUM=1", "16 of 210", "the same rate before 0047 and 0048",
    "quantize_row_q8_1_ref", "PRIORITIZE_DMMV=1", "never deployed", "ggml-org/llama.cpp#31247",
    "#31247 ported to SYCL", "#33418", "#33155",
    # flash attention's quantizer: CUDA's open fix, ported in this candidate
    "flash attention's from open PR #33425", "GGML_SYCL_FA_ALL_QUANTS",
])
def test_the_note_says_what_the_card_found_and_what_the_patch_does(said):
    assert said in NOTE, said
